import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

from backend.design import Design, InitialDesign, compile_sql, initial_design
from backend.review import AnalysisWire, ConflictScan, CoverageWire, Finding, Findings, analyze, coverage, diagnosis, rules


class ReviewTests(unittest.TestCase):
    def test_coverage_excludes_replaced_rules_and_flags_application_logic(self):
        response = CoverageWire.model_validate(dict(items=[
            dict(quote=0, status="missing", detail="old", repairable=True, application_logic=False, superseded=True),
            dict(quote=1, status="covered", detail="requires application logic", repairable=True,
                 application_logic=True, superseded=False),
            dict(quote=3, status="covered", detail="unverified", repairable=False,
                 application_logic=False, superseded=False),
        ]))
        history = [dict(role="user", content="The former rule."), dict(role="user", content="The replacement rule.")]
        with patch("backend.review.structured", return_value=response):
            report, unverified = coverage(None, None, history, Design())
        self.assertEqual(unverified, 1)
        self.assertEqual([(item.quote, item.status, item.repairable) for item in report.items],
                         [("The replacement rule.", "partial", False)])

    def test_conflict_quotes_must_be_exact_user_evidence(self):
        reported = AnalysisWire.model_validate(dict(state="conflict", assumptions=[], question=None, review=True,
            continuation=False, conflicts=[dict(title="Retention", evidence=[0, 1],
            reason="The same records cannot be erased and retained.", options=["retain", "erase"], question="Which policy?")]))
        empty = ConflictScan(uniqueness=[], lifecycle=[], invariants=[], other=[])
        with patch("backend.review.structured", side_effect=[reported, empty, reported, empty]):
            history = [dict(role="user", content="Please retain rows. Also erase rows.")]
            self.assertEqual(analyze(None, None, history, Design()).conflicts[0].quotes,
                             ["Please retain rows.", "Also erase rows."])
            history = [dict(role="user", content="Please retain rows."), dict(role="assistant", content="erase rows")]
            with self.assertRaisesRegex(ValueError, "사용자 발언"):
                analyze(None, None, history, Design())

    def test_rules_and_ai_references(self):
        spec = InitialDesign.model_validate(dict(tables=[
            dict(name="Artist", columns=[dict(name="id", type="INTEGER", unique=True)], primary_key=["id"]),
            dict(name="Track", columns=[dict(name="id", type="INTEGER"), dict(name="artist", type="INTEGER")],
                 primary_key=["id"], foreign_keys=[dict(columns=["artist"], target_table="Artist",
                                                        target_columns=["id"], on_delete="CASCADE")])
        ]))
        design, *_ = initial_design(Design(), spec)
        deterministic = rules(design)
        self.assertEqual({item.title for item in deterministic}, {"중복 고유성 선언", "연쇄 삭제 정책", "외래키 인덱스 검토"})
        incoming = Finding.model_validate(dict(severity="warning", title="Invalid reference",
            references=[dict(table="Track", columns=["made_up"])], problem="p", evidence="e", impact="i",
            recommendation="r", fixable=False))
        with patch("backend.review.structured", return_value=Findings(items=[incoming, deterministic[0]])):
            self.assertEqual(diagnosis(None, None, design, [], deterministic), [])

    def test_fk_indexes_use_left_prefix_and_do_not_repeat_ai_suggestions(self):
        spec = InitialDesign.model_validate(dict(tables=[
            dict(name="People", columns=[dict(name="id", type="INTEGER")], primary_key=["id"]),
            dict(name="Log", columns=[dict(name="person", type="INTEGER"), dict(name="day", type="TEXT")],
                 primary_key=["person", "day"], foreign_keys=[dict(columns=["person"], target_table="People", target_columns=["id"])]),
            dict(name="Late", columns=[dict(name="person", type="INTEGER"), dict(name="day", type="TEXT")],
                 primary_key=["day", "person"], foreign_keys=[dict(columns=["person"], target_table="People", target_columns=["id"])]),
        ]))
        design, *_ = initial_design(Design(), spec)
        deterministic = rules(design)
        self.assertEqual([rule.references[0].table for rule in deterministic if rule.category == "fk_index"], ["Late"])
        self.assertFalse(any(rule.category == "key_redundancy" for rule in deterministic))
        fake = Finding(severity="suggestion", category="fk_index", title="Create index", references=[
            dict(table="Log", columns=["person"])], problem="p", evidence="e", impact="i", recommendation="r", fixable=True)
        note = fake.model_copy(update=dict(category="normalization", severity="note", title="Intentional snapshot"))
        with patch("backend.review.structured", return_value=Findings(items=[fake, note])):
            findings = diagnosis(None, None, design, [], deterministic)
        self.assertEqual([(f.title, f.fixable) for f in findings], [("Intentional snapshot", False)])

    def test_sqlite_composite_pk_and_parent_delete_behavior(self):
        for policy in ("RESTRICT", "SET NULL"):
            spec = InitialDesign.model_validate(dict(tables=[
                dict(name="Person", columns=[dict(name="id", type="INTEGER")], primary_key=["id"]),
                dict(name="History", columns=[dict(name="entry", type="INTEGER"), dict(name="day", type="TEXT"),
                    dict(name="person_id", type="INTEGER"), dict(name="saved_name", type="TEXT")],
                    primary_key=["entry", "day"], foreign_keys=[dict(columns=["person_id"], target_table="Person",
                    target_columns=["id"], on_delete=policy)]),
            ]))
            design, *_ = initial_design(Design(), spec)
            with closing(sqlite3.connect(":memory:")) as conn, conn:
                conn.executescript(compile_sql(design))
                conn.execute("INSERT INTO Person VALUES (1)")
                conn.execute("INSERT INTO History VALUES (1,'Mon',1,'Ada'),(1,'Tue',1,NULL)")
                if policy == "RESTRICT":
                    with self.assertRaises(sqlite3.IntegrityError):
                        conn.execute("DELETE FROM Person WHERE id=1")
                else:
                    conn.execute("DELETE FROM Person WHERE id=1")
                    self.assertEqual(conn.execute("SELECT person_id,saved_name FROM History ORDER BY day").fetchall(),
                                     [(None, "Ada"), (None, None)])

    def test_agent_preserves_saved_design_when_essential_coverage_fails(self):
        from types import SimpleNamespace
        from backend.agent import TurnIntent, run_agent
        from backend.review import Analysis, Coverage, CoverageReport
        from backend.test_workspace import tool_call

        history = [dict(role="user", content="이력 행을 보존하고 참조하는 부모 행은 제거할 수 있어야 합니다.")]
        operation = dict(tables=[dict(name="Log", columns=[dict(name="id", type="INTEGER")], primary_key=["id"])])
        for essential in (True, False):
            with self.subTest(essential=essential):
                outputs = iter([
                    SimpleNamespace(output=[tool_call("get_design", {})]),
                    SimpleNamespace(output=[tool_call("create_initial_design", operation)]),
                    SimpleNamespace(output=[], output_text="완료했습니다."),
                ])
                client = SimpleNamespace(responses=SimpleNamespace(create=lambda **_: next(outputs)))
                report = CoverageReport(items=[Coverage(quote=history[0]["content"], status="application",
                    essential=essential, detail="자동 복사 처리가 필요합니다.", repairable=False)])
                with (
                    patch("backend.agent.classify_turn", return_value=TurnIntent(scope="design", actions=[], question=None)),
                    patch("backend.agent.analyze", return_value=Analysis(state="clear", assumptions=[], conflicts=[],
                        question=None, review=False, continuation=False)),
                    patch("backend.agent.coverage", return_value=(report, 0)),
                ):
                    result = run_agent(client, "mock", history, Design(), database=object())
                self.assertEqual(result.design is None, essential)
                self.assertEqual(bool(result.errors), essential)

    def test_optional_storage_is_checked_against_nullable_columns(self):
        design, *_ = initial_design(Design(), InitialDesign.model_validate(dict(tables=[
            dict(name="Log", primary_key=["id"], columns=[
                dict(name="id", type="INTEGER"), dict(name="comment", type="TEXT")])
        ])))
        wire = CoverageWire.model_validate(dict(items=[
            dict(quote=0, status="partial", detail="Optional field", repairable=False, application_logic=False,
                 superseded=False, essential=False, optional_storage=dict(table="Log", column="comment")),
        ]))
        with patch("backend.review.structured", return_value=wire):
            report, _ = coverage(None, None, [dict(role="user", content="A comment may be recorded.")], design)
            self.assertEqual(report.items[0].status, "covered")
            design.tables[0].columns[1].not_null = True
            report, _ = coverage(None, None, [dict(role="user", content="A comment may be recorded.")], design)
            self.assertEqual(report.items[0].status, "partial")
