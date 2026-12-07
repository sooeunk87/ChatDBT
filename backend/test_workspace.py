"""Exercise the real HTTP API using an isolated database and synthetic AI."""
import json
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4
from types import SimpleNamespace

import uvicorn

from backend.main import create_app
from backend.agent import AgentResult, TOOLS, run_agent
from backend.design import Design


def tool_call(name, arguments):
    data = dict(type="function_call", name=name, arguments=json.dumps(arguments), call_id=str(uuid4()))
    return SimpleNamespace(**data, model_dump=lambda **kwargs: data)


def scripted_agent(history, design, batches):
    outputs = [SimpleNamespace(output=[tool_call("get_design", {})])]
    for batch in batches:
        name, arguments = ("create_initial_design", batch) if isinstance(batch, dict) else (
            "apply_design_changes", dict(operations=batch))
        outputs.append(SimpleNamespace(output=[tool_call(name, arguments)]))
    outputs.append(SimpleNamespace(output=[], output_text="설계 초안을 검토했습니다."))
    iterator = iter(outputs)

    def create(**kwargs):
        assert kwargs["store"] is False
        assert kwargs["tools"]
        if len(kwargs["input"]) > len(history):
            assert kwargs["input"][-1]["type"] == "function_call_output"
        return next(iterator)

    return run_agent(SimpleNamespace(responses=SimpleNamespace(create=create)), "mock", history, design)


def initial_table(name, **extra):
    return {**dict(name=name, columns=[dict(name="id", type="INTEGER")], primary_key=["id"]), **extra}


def table_ops(name):
    return [
        dict(op="add_table", name=name),
        dict(op="add_column", table=name, column=dict(name="id", type="INTEGER")),
        dict(op="set_keys", table=name, primary_key=["id"]),
    ]


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.calls = []
        self.provider_fails = False
        self.batches = None
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()

        def respond(history):
            self.calls.append(history)
            self.entered.set()
            self.release.wait(5)
            if self.provider_fails:
                raise RuntimeError("mock provider unavailable")
            return "테스트 답변"

        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.addCleanup(self.listener.close)
        self.base = "http://127.0.0.1:" + str(self.listener.getsockname()[1])
        def agent(history, design):
            if self.batches is not None and not self.provider_fails:
                return scripted_agent(history, design, self.batches)
            return AgentResult(respond(history))

        app = create_app(Path(directory.name) / "integration.sqlite3", agent=agent)
        self.server = uvicorn.Server(uvicorn.Config(app, log_level="critical"))
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [self.listener]}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        deadline = time.monotonic() + 5
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("Test server did not start")
            time.sleep(0.02)

    def stop(self):
        self.release.set()
        self.server.should_exit = True
        self.thread.join(6)

    def call(self, path, method="GET", payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = Request(self.base + path, method=method, data=data, headers={"Content-Type": "application/json"})
        try:
            res = urlopen(req, timeout=8)
        except HTTPError as error:
            res = error
        with res:
            body = res.read()
            return res.status, json.loads(body) if body else None

    def new_project(self, name):
        status, result = self.call("/api/projects", "POST", {"name": name})
        self.assertEqual(status, 201)
        return "/api/projects/" + result["id"]

    def test_crud_failure_retry_history_and_isolation(self):
        first = self.new_project("출결")
        second = self.new_project("재고")
        self.assertEqual(self.call(first, "PATCH", {"name": "출결 기록"})[1]["name"], "출결 기록")
        turn = {"request_id": str(uuid4()), "message": "교시별 출결을 기록해요."}
        self.provider_fails = True
        self.assertEqual(self.call(first + "/chat", "POST", turn)[0], 502)
        self.assertEqual(self.call(first + "/chat")[1][0]["status"], "failed")
        self.provider_fails = False
        status, result = self.call(first + "/chat", "POST", turn)
        self.assertEqual(status, 200)
        self.assertEqual(self.call(first + "/chat", "POST", turn)[1], result)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.call(first + "/chat")[1], [result])
        self.assertEqual(self.call(second + "/chat")[1], [])
        self.assertEqual(self.call(first + "/chat", "POST", {**turn, "message": "다른 입력"})[0], 409)
        self.assertEqual(self.call(first, "DELETE")[0], 204)
        self.assertEqual(self.call(first + "/chat")[0], 404)
        self.assertEqual(len(self.call("/api/projects")[1]), 1)

    def test_concurrent_request_and_next_turn_context(self):
        path = self.new_project("도서관") + "/chat"
        first = {"request_id": str(uuid4()), "message": "회원별 대출이에요."}
        self.release.clear()
        replies = []
        worker = threading.Thread(target=lambda: replies.append(self.call(path, "POST", first)))
        worker.start()
        try:
            self.assertTrue(self.entered.wait(3))
            self.assertEqual(self.call(path, "POST", first)[0], 409)
            self.assertEqual(self.call(path)[1][0]["status"], "pending")
        finally:
            self.release.set()
            worker.join(8)
        self.assertEqual(replies[0][0], 200)
        self.assertEqual(self.call(path, "POST", {"request_id": str(uuid4()), "message": "반납도 관리해요."})[0], 200)
        self.assertEqual([item["role"] for item in self.calls[-1]], ["user", "assistant", "user"])
        self.assertEqual(len(self.call(path)[1]), 2)

    def test_design_tools_sql_persistence_and_confirmation(self):
        path = self.new_project("출결")
        self.assertEqual(self.call(path + "/design")[1]["version"], 0)

        def turn(batches, message="설계 변경"):
            self.batches = batches
            status, data = self.call(path + "/chat", "POST", dict(request_id=str(uuid4()), message=message))
            self.assertEqual(status, 200)
            return data

        initial = dict(tables=[
            initial_table("student"),
            initial_table("attendance", columns=[dict(name="id", type="INTEGER"),
                          dict(name="student_id", type="INTEGER", not_null=True)],
                          foreign_keys=[dict(columns=["student_id"], target_table="student", target_columns=["id"])]),
        ])
        self.assertEqual(turn([initial])["work"]["status"], "applied")
        first = self.call(path + "/design")[1]
        student, attendance = first["tables"]
        self.assertEqual(attendance["foreign_keys"][0]["target_table"], student["id"])
        self.assertEqual(attendance["foreign_keys"][0]["target_columns"], student["primary_key"])
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript(first["sql"])
            conn.execute("INSERT INTO student(id) VALUES (1)")
            conn.execute("INSERT INTO attendance(id,student_id) VALUES (1,1)")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO attendance(id,student_id) VALUES (2,2)")
        edit = [dict(op="rename_table", table=student["id"], name="learner"),
                dict(op="add_column", table=student["id"], column=dict(name="phone", type="TEXT"))]
        self.assertEqual(turn([edit, table_ops("teacher")])["work"]["status"], "applied")
        second = self.call(path + "/design")[1]
        self.assertEqual(second["tables"][0]["id"], student["id"])
        self.assertEqual(second["tables"][1], attendance)
        self.assertIn('REFERENCES "learner"', second["sql"])
        invalid = [[dict(op="drop_table", table=student["id"])]]
        self.assertEqual(turn(invalid)["work"]["status"], "failed")
        self.assertEqual(self.call(path + "/design")[1], second)

        deletion = [[dict(op="drop_fk", table=attendance["id"], target=attendance["foreign_keys"][0]["id"]),
                     dict(op="drop_table", table=student["id"])]]
        first_prompt = turn(deletion)
        self.assertEqual(first_prompt["work"]["status"], "confirmation")
        self.assertEqual(self.call(path + "/design")[1], second)
        self.assertEqual(self.call(path + "/design/proposals/" + first_prompt["request_id"], "POST", {"approve": False})[1]["work"]["status"], "cancelled")
        self.assertEqual(self.call(path + "/design")[1], second)
        second_prompt = turn(deletion)
        endpoint = path + "/design/proposals/" + second_prompt["request_id"]
        self.assertEqual(self.call(endpoint, "POST", {"approve": True})[1]["work"]["status"], "applied")
        final = self.call(path + "/design")[1]
        self.assertEqual(final["version"], second["version"] + 1)
        self.assertEqual([table["name"] for table in final["tables"]], ["attendance", "teacher"])
        self.assertEqual(self.call(endpoint, "POST", {"approve": True})[0], 200)
        self.assertEqual(self.call(path + "/design")[1], final)
        self.provider_fails = True
        self.assertEqual(self.call(path + "/chat", "POST", dict(request_id=str(uuid4()), message="다른 수정"))[0], 502)
        self.assertEqual(self.call(path + "/design")[1], final)

    def test_text_response_and_late_tool_failure_do_not_commit(self):
        path = self.new_project("검증")
        text_only = SimpleNamespace(output=[], output_text='{"operations":[{"op":"add_table","name":"phantom"}]}')
        self.assertIsNone(run_agent(SimpleNamespace(responses=SimpleNamespace(create=lambda **kwargs: text_only)),
                                    "mock", [], Design()).design)
        self.batches = [dict(tables=[initial_table("member")]), [dict(op="drop_table", table="missing")]]
        self.assertEqual(self.call(path + "/chat", "POST", dict(request_id=str(uuid4()), message="잘못된 혼합 변경"))[1]["work"]["status"], "failed")
        self.assertEqual(self.call(path + "/design")[1]["version"], 0)

    def test_strict_contract_and_invalid_tool_retry(self):
        tools = {tool["name"]: tool for tool in TOOLS}
        changes = tools["apply_design_changes"]
        self.assertTrue(changes["strict"])
        definitions = changes["parameters"]["$defs"]
        self.assertEqual(set(definitions["add_column"]["properties"]), {"op", "table", "column"})
        self.assertEqual(set(definitions["ColumnSpec"]["required"]),
                         {"name", "type", "not_null", "unique", "description", "default"})
        bad = dict(operations=[dict(op="add_column", table="member", target="$phone",
                                    column=dict(name="phone", type="TEXT"))])
        good = dict(operations=[dict(op="add_column", table="member", column=dict(name="phone", type="TEXT"))])
        first = scripted_agent([], Design(), [dict(tables=[initial_table("member")])]).design
        calls = iter([
            SimpleNamespace(output=[tool_call("get_design", {})]),
            SimpleNamespace(output=[tool_call("apply_design_changes", bad)]),
            SimpleNamespace(output=[tool_call("apply_design_changes", good)]),
            SimpleNamespace(output=[], output_text="완료"),
        ])

        def create(**kwargs):
            last = kwargs["input"][-1] if kwargs["input"] else {}
            if last.get("type") == "function_call_output" and json.loads(last["output"])["status"] == "error":
                output = json.loads(last["output"])
                self.assertEqual(kwargs["tool_choice"], "auto")
                self.assertEqual(output["status"], "error")
                self.assertIn("operations.0.add_column.target", output["errors"][0])
            return next(calls)

        result = run_agent(SimpleNamespace(responses=SimpleNamespace(create=create)), "mock", [], first)
        self.assertEqual([column.name for column in first.tables[0].columns], ["id"])
        self.assertEqual([column.name for column in result.design.tables[0].columns], ["id", "phone"])
        self.assertEqual(result.errors, [])

    def test_ambiguous_intent_returns_question_without_database_tools(self):
        def create(**kwargs):
            self.assertNotIn("tools", kwargs)
            return SimpleNamespace(output_text='{"scope":"clarify","actions":[],"question":"어느 기록을 삭제할까요?"}')

        trace = []
        result = run_agent(SimpleNamespace(responses=SimpleNamespace(create=create)), "mock",
                           [{"role": "user", "content": "정리해 줘."}], Design(),
                           lambda *_: self.fail("unexpected database call"), trace)
        self.assertEqual(result.reply, "어느 기록을 삭제할까요?")
        self.assertEqual(trace, ["clarify"])
        self.assertIsNone(result.data_proposal)

    def test_repeated_failure_stops_execution_and_allows_text(self):
        request = tool_call("query_database", {"sql": "SELECT * FROM missing"})
        replay = tool_call("query_database", {"sql": "SELECT * FROM missing"})
        responses = iter([
            SimpleNamespace(output_text='{"scope":"read","actions":[],"question":null}'),
            SimpleNamespace(output=[tool_call("get_database_schema", {})]),
            SimpleNamespace(output=[request]),
            SimpleNamespace(output=[replay]),
            SimpleNamespace(output=[], output_text="어느 테이블을 조회할까요?"),
        ])
        tools = []
        def create(**kwargs):
            tools.append(kwargs.get("tools"))
            return next(responses)

        executed = []
        def database(name, _):
            executed.append(name)
            if name == "query_database":
                raise ValueError("테이블이 없습니다.")
            return {"status": "ok", "tables": []}

        result = run_agent(SimpleNamespace(responses=SimpleNamespace(create=create)), "mock", [], Design(), database)
        self.assertEqual(executed, ["get_database_schema", "query_database"])
        self.assertEqual(tools[-1], [])
        self.assertEqual(result.reply, "어느 테이블을 조회할까요?")

    def test_database_http_build_crud_cancel_and_stale_confirmation(self):
        path = self.new_project("데이터 작업")
        root = path + "/database"
        self.batches = [dict(tables=[initial_table("sample")])]
        self.assertEqual(self.call(path + "/chat", "POST", dict(request_id=str(uuid4()), message="설계"))[0], 200)
        self.assertEqual(self.call(root + "/build", "POST", {})[1]["status"], "built")
        self.assertEqual(self.call(root + "/build", "POST", {})[0], 409)
        proposal = dict(sql="INSERT INTO sample VALUES(1)", request_id=str(uuid4()))
        self.assertEqual(self.call(root + "/sql-proposals", "POST", proposal)[1]["preview"]["changed"], 1)
        self.assertEqual(self.call(root + "/rows/sample")[1]["total"], 0)
        decision = root + "/proposals/" + proposal["request_id"]
        self.assertEqual(self.call(decision, "POST", dict(approve=False))[1]["status"], "cancelled")
        self.assertEqual(self.call(decision, "POST", dict(approve=True))[0], 409)
        proposal["request_id"] = str(uuid4())
        self.assertEqual(self.call(root + "/sql-proposals", "POST", proposal)[0], 200)
        row = dict(request_id=str(uuid4()), revision=0, action="insert", table="sample",
                   key=[], values=[dict(column="id", value=2)])
        self.assertEqual(self.call(root + "/rows", "POST", row)[1]["changed"], 1)
        self.assertEqual(self.call(root + "/rows", "POST", row)[1]["changed"], 1)
        self.assertEqual(self.call(root + "/proposals/" + proposal["request_id"], "POST", dict(approve=True))[0], 409)
        self.assertEqual(self.call(root + "/query", "POST", dict(sql="SELECT count(*) FROM sample"))[1]["rows"], [[1]])
        self.assertEqual(self.call(root + "/query", "POST", dict(sql="SELECT * FROM _chatdbt_state"))[0], 400)

    def test_direct_design_reuses_validation_and_confirmation(self):
        path = self.new_project("직접 편집")
        edits = path + "/design/edits"
        start = dict(request_id=str(uuid4()), version=0, operations=table_ops("sample"))
        status, outcome = self.call(edits, "POST", start)
        self.assertEqual(status, 200)
        self.assertEqual(outcome["status"], "applied")
        self.assertEqual(self.call(edits, "POST", start)[1], outcome)
        first = self.call(path + "/design")[1]
        self.assertIn('CREATE TABLE "sample"', first["sql"])
        self.assertEqual(self.call(edits, "POST", {**start, "request_id": str(uuid4())})[0], 409)
        bad = dict(request_id=str(uuid4()), version=1, operations=[dict(op="drop_column", table="sample", target="id")])
        self.assertEqual(self.call(edits, "POST", bad)[0], 400)
        deletion = dict(request_id=str(uuid4()), version=1, operations=[dict(op="drop_table", table="sample")])
        self.assertEqual(self.call(edits, "POST", deletion)[1]["status"], "confirmation")
        self.assertEqual(self.call(path + "/design")[1], first)
        decision = edits + "/" + deletion["request_id"]
        self.assertEqual(self.call(decision, "POST", dict(approve=False))[1]["status"], "cancelled")
        self.assertEqual(self.call(decision, "POST", dict(approve=True))[0], 409)
        deletion["request_id"] = str(uuid4())
        self.assertEqual(self.call(edits, "POST", deletion)[1]["status"], "confirmation")
        self.assertEqual(self.call(edits + "/" + deletion["request_id"], "POST", dict(approve=True))[1]["status"], "applied")
        self.assertEqual(self.call(path + "/design")[1]["tables"], [])

    def test_erd_snapshot_checks_final_diff_version_and_database_isolation(self):
        path = self.new_project("ERD 임시 편집")
        edits = path + "/design/edits"
        ops = table_ops("students") + [
            dict(op="add_column", table="students", column=dict(name="grade", type="INTEGER")),
            dict(op="add_column", table="students", column=dict(name="birthdate", type="TEXT")),
        ]
        self.assertEqual(self.call(edits, "POST", dict(request_id=str(uuid4()), version=0, operations=ops))[0], 200)
        original = self.call(path + "/design")[1]

        def draft(tables, version=original["version"]):
            return self.call(edits, "POST", dict(request_id=str(uuid4()), version=version, draft=dict(tables=tables)))

        no_change = draft(original["tables"])[1]
        self.assertEqual(no_change["counts"], dict(added=0, modified=0, deleted=0))
        self.assertEqual(self.call(path + "/design")[1], original)
        table = original["tables"][0]
        self.assertEqual(draft([{**table, "columns": []}])[0], 400)
        renamed = draft([{**table, "name": "enrolled"}])[1]
        self.assertEqual(renamed["status"], "applied")
        self.assertEqual(renamed["design"]["tables"][0]["id"], table["id"])
        self.assertEqual(renamed["design"]["tables"][0]["columns"], table["columns"])
        self.assertEqual(draft([table])[0], 409)
        self.assertEqual(self.call(path + "/database")[1]["status"], "unbuilt")
        self.assertEqual(self.call(path + "/database/build", "POST", {})[0], 200)
        snapshot = renamed["design"]
        table = snapshot["tables"][0]
        columns = [table["columns"][0], {**table["columns"][1], "type": "TEXT"}]
        altered = dict(table, description="변경", columns=columns)
        _, outcome = draft([altered], snapshot["version"])
        self.assertEqual(outcome["status"], "confirmation")
        self.assertCountEqual(outcome["risks"], [
            "자료형 변경 — enrolled.grade · INTEGER → TEXT", "컬럼 삭제 — enrolled.birthdate",
        ])
        self.assertEqual(self.call(path + "/design")[1], snapshot)
        decision = edits + "/" + outcome["request_id"]
        applied = self.call(decision, "POST", dict(approve=True))[1]
        self.assertEqual(applied["design"]["tables"], [altered])
        self.assertEqual(self.call(decision, "POST", dict(approve=True))[1], applied)
        self.assertEqual(self.call(path + "/database")[1]["status"], "outdated")
        self.assertEqual(self.call(path + "/database/query", "POST", dict(sql="SELECT birthdate FROM enrolled"))[0], 200)

    def test_erd_snapshot_preserves_large_integer_default_and_check(self):
        path = self.new_project("정확한 설계 값")
        edits = path + "/design/edits"
        value = 9223372036854775807
        ops = table_ops("exact_values") + [
            dict(op="add_column", table="exact_values", column=dict(name="amount", type="INTEGER", default=value)),
            dict(op="set_checks", table="exact_values", checks=[dict(column="amount", op="<=", values=[value])]),
        ]
        self.assertEqual(self.call(edits, "POST", dict(request_id=str(uuid4()), version=0, operations=ops))[0], 200)
        exact = self.call(path + "/design?exact=true")[1]
        table = exact["tables"][0]
        encoded = dict(integer64=str(value))
        self.assertEqual(table["columns"][1]["default"], encoded)
        self.assertEqual(table["checks"][0]["values"], [encoded])
        table["name"] = "exact_renamed"
        status, saved = self.call(edits, "POST", dict(request_id=str(uuid4()), version=1, draft=dict(tables=[table])))
        self.assertEqual(status, 200)
        self.assertEqual(saved["status"], "applied")
        normal = self.call(path + "/design")[1]["tables"][0]
        self.assertEqual(normal["columns"][1]["default"], value)
        self.assertEqual(normal["checks"][0]["values"], [value])

    def test_dummy_request_rejects_limits_and_unavailable_targets_before_ai(self):
        path = self.new_project("더미 대상 검증")

        def send(table, count):
            return self.call(path + "/chat", "POST", dict(request_id=str(uuid4()),
                message=f"더미 데이터 생성 · 테이블: {table} · {count}행"))

        self.assertEqual(send("sample", 101)[0], 422)
        self.assertEqual(send("sample", 5)[0], 409)
        self.assertEqual(self.call(path + "/design/edits", "POST", dict(request_id=str(uuid4()),
            version=0, operations=table_ops("sample")))[0], 200)
        self.assertEqual(self.call(path + "/database/build", "POST", {})[0], 200)
        self.assertEqual(send("unknown", 5)[0], 422)
        self.assertEqual(self.call(path + "/chat")[1], [])
        self.assertEqual(self.calls, [])
