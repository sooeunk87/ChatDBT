"""Real CSV and minimal OOXML files for importer boundary and transaction tests."""
import csv
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from uuid import uuid4
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi.testclient import TestClient

from backend.main import create_app
from backend.tabular import TabularFile

SPREADSHEET = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
RELATION = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"


def cell(address, value):
    return f'<c r="{address}" t="inlineStr"><is><t xml:space="preserve">{escape(value)}</t></is></c>'


def sheet(part):
    return f'<worksheet xmlns="{SPREADSHEET}">{part}</worksheet>'


def workbook_fixture(*, multi=True, missing_cache=False):
    """Emit actual XLSX XML to control stored formula results and Excel number styles."""
    first = (
        '<sheetData><row r="1">' +
        ''.join(cell(f"{column}1", name) for column, name in zip(
            "ABCDEFGH", ("member_id", "이름", "", "이름", "날짜", "시간", "계산", "논리"))) +
        '</row><row r="2">' +
        '<c r="A2" s="1"><v>12</v></c>' + cell("B2", "한글 이름") +
        '<c r="E2" s="2"><v>46023</v></c><c r="F2" s="3"><v>0.5</v></c>' +
        '<c r="G2"><f>1+2</f>' + ('' if missing_cache else '<v>3</v>') + '</c>' +
        '<c r="H2" t="b"><v>1</v></c></row><row r="3">' +
        cell("A3", "00013") + cell("B3", "다른 이름") +
        '</row></sheetData><mergeCells count="1"><mergeCell ref="B2:C2"/></mergeCells>'
    )
    second = ('<sheetData><row r="1">' + cell("A1", "event_id") + cell("B1", "member_id") +
              '</row><row r="2"><c r="A2"><v>8</v></c>' + cell("B2", "00012") +
              '</row><row r="3"><c r="A3"><v>9</v></c>' + cell("B3", "00012") + '</row></sheetData>')
    hidden = '<sheetData><row r="1">' + cell("A1", "hidden_value") + '</row><row r="2">' + cell("A2", "숨김") + '</row></sheetData>'
    sheets = [("Members", "", first)]
    if multi:
        sheets.extend([("Events", "", second), ("Hidden", "hidden", hidden)])
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                         '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                         '<Default Extension="xml" ContentType="application/xml"/>'
                         '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                         '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                         + ''.join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                                   for i in range(1, len(sheets) + 1)) + '</Types>')
        archive.writestr("_rels/.rels", f'<Relationships xmlns="{PACKAGE}"><Relationship Id="doc" '
                         f'Type="{RELATION}officeDocument" Target="xl/workbook.xml"/></Relationships>')
        archive.writestr("xl/workbook.xml", f'<workbook xmlns="{SPREADSHEET}" xmlns:r="{RELATION.rstrip("/")}"><sheets>' +
                         ''.join(f'<sheet name="{name}" sheetId="{i}" r:id="s{i}" state="{state or "visible"}"/>'
                                 for i, (name, state, _) in enumerate(sheets, 1)) + '</sheets></workbook>')
        archive.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{PACKAGE}">'
                         f'<Relationship Id="styles" Type="{RELATION}styles" Target="styles.xml"/>'
                         + ''.join(f'<Relationship Id="s{i}" Type="{RELATION}worksheet" Target="worksheets/sheet{i}.xml"/>'
                           for i in range(1, len(sheets) + 1)) + '</Relationships>')
        archive.writestr("xl/styles.xml", f'<styleSheet xmlns="{SPREADSHEET}">'
                         '<numFmts count="1"><numFmt numFmtId="164" formatCode="00000"/></numFmts>'
                         '<fonts count="1"><font/></fonts><fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
                         '<borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs>'
                         '<cellXfs count="4"><xf/><xf numFmtId="164"/><xf numFmtId="14"/><xf numFmtId="21"/></cellXfs>'
                         '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')
        for i, (_, _, content) in enumerate(sheets, 1):
            archive.writestr(f"xl/worksheets/sheet{i}.xml", sheet(content))
    return output.getvalue()


def csv_fixture(encoding="utf-8", delimiter=","):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter=delimiter)
    writer.writerow(["코드", "description", "exact", "quantity", "quarter", "empty"])
    writer.writerow(["00123", '한글,"인용"\n다음 줄', "99999999999999999999.00000000000001", "3", "0.25", ""])
    writer.writerow(["00001", "기호 !", "18446744073709551615", "4", "0.50", ""])
    return stream.getvalue().encode(encoding)


def drafts(report, selected=None):
    return [dict(sheet=item["sheet"], name=item["table"],
                 columns=[col["name"] for col in item["columns"]], types=[col["type"] for col in item["columns"]],
                 primary_key=[]) for item in report["sheets"] if selected is None or item["sheet"] in selected]


class TabularTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.app = create_app(self.root / "workspace.sqlite3")

    def inspect_file(self, client, name, content, **params):
        result = client.post("/api/tabular/inspect", headers={"X-Import-Filename": name}, content=content, params=params)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def validate(self, client, report, **settings):
        response = client.post(f"/api/tabular/{report['ticket']}/validate", json=settings)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def confirm_new(self, client, token, name="Spreadsheet"):
        response = client.post("/api/imports/confirm", json={"token": token, "name": name})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_csv_and_excel_into_existing_project_and_cancel(self):
        with TestClient(self.app) as client:
            for filename, payload in (("demo.csv", csv_fixture()), ("demo.xlsx", workbook_fixture(multi=False))):
                with self.subTest(filename=filename):
                    item = client.post("/api/projects", json={"name": "Existing project"}).json()
                    base = f"/api/projects/{item['id']}"
                    parsed = self.inspect_file(client, filename, payload)
                    config = drafts(parsed)
                    validation = self.validate(client, parsed, tables=config)
                    self.assertTrue(validation["token"], validation)
                    cancelled = client.delete(f"/api/tabular/{parsed['ticket']}")
                    self.assertEqual(cancelled.status_code, 204)
                    self.assertEqual(client.post(base + "/imports/confirm", json={"token": validation["token"]}).status_code, 409)
                    self.assertEqual(client.get(base + "/design").json()["tables"], [])
                    self.assertEqual(client.get(base + "/database").json()["status"], "unbuilt")

                    parsed = self.inspect_file(client, filename, payload)
                    validation = self.validate(client, parsed, tables=config)
                    response = client.post(base + "/imports/confirm", json={"token": validation["token"]})
                    self.assertEqual(response.status_code, 201, response.text)
                    self.assertEqual(response.json(), item)
                    table = config[0]["name"]
                    stored = client.get(base + "/database/rows/" + table).json()
                    self.assertEqual(len(stored["rows"]), 2)
                    self.assertEqual([row[0] for row in stored["rows"]],
                                     [row["values"][0] for row in validation["preview"][0]["rows"]])
                    self.assertEqual(client.get(base + "/database").json()["status"], "built")

    def test_csv_detection_and_lossless_create(self):
        for encoding, delimiter, expected in (("utf-8", ",", "comma"), ("utf-8-sig", ";", "semicolon"),
                                               ("cp949", "\t", "tab")):
            parsed = TabularFile("demo.csv", csv_fixture(encoding, delimiter), True, "auto", "auto", "string")
            self.assertEqual(parsed.delimiter, expected)
            self.assertEqual(parsed.encoding, "cp949" if encoding == "cp949" else "utf8")
            self.assertEqual(parsed.rows(0)[0][1][1], '한글,"인용"\n다음 줄')
            self.assertEqual(parsed.profiles[0]["columns"][0]["type"], "TEXT")
            self.assertEqual(parsed.profiles[0]["columns"][3]["type"], "INTEGER")
            self.assertEqual(parsed.profiles[0]["columns"][4]["type"], "TEXT")
        with TestClient(self.app) as client:
            parsed = self.inspect_file(client, "demo.csv", csv_fixture(), empty="string")
            config = drafts(parsed)
            config[0]["types"][3] = "TEXT"
            config[0]["primary_key"] = [0]
            final = self.validate(client, parsed, tables=config)
            self.assertTrue(final["token"])
            self.assertEqual(final["row_count"], 2)
            project = self.confirm_new(client, final["token"])
            self.assertEqual(project, self.confirm_new(client, final["token"]))
            base = "/api/projects/" + project["id"]
            response = client.get(base + "/database/rows/demo").json()
            expected = [list(row) for _, row in TabularFile("demo.csv", csv_fixture(), True, "auto", "auto", "string").rows(0)]
            self.assertEqual(sorted(response["rows"]), sorted(expected))
            self.assertEqual(response["columns"][0], "코드")
            for dialect in ("sqlite", "mariadb", "mysql"):
                self.assertEqual(client.get(base + "/design/sql", params={"dialect": dialect}).status_code, 200)

    def test_workbook_multiple_sheets_cache_and_confirmed_relationship(self):
        for multi in (True, False):
            source = TabularFile("example.xlsx", workbook_fixture(multi=multi), True, "auto", "auto", "null")
            self.assertEqual(len(source.sheets), 3 if multi else 1)
            self.assertEqual(source.rows(0)[0][1], ("00012", "한글 이름", None, None, "2026-01-01", "12:00:00", "3", "true"))
            self.assertEqual([c["name"] for c in source.profiles[0]["columns"]][:4], ["member_id", "이름", "column_3", "이름_2"])
        with TestClient(self.app) as client:
            parsed = self.inspect_file(client, "actual.xlsx", workbook_fixture())
            self.assertTrue(parsed["sheets"][2]["hidden"])
            suggestions = client.post(f"/api/tabular/{parsed['ticket']}/suggest", json={"sheets":[0,1]}).json()
            link = dict(sheet=1, column=1, parent_sheet=0, parent_column=0)
            self.assertIn(link, suggestions["relations"])
            config = drafts(parsed, [0, 1])
            without_keys = self.validate(client, parsed, tables=config)
            project = self.confirm_new(client, without_keys["token"], "Unconfirmed candidates")
            design = client.get(f"/api/projects/{project['id']}/design").json()
            self.assertFalse(design["tables"][0]["primary_key"])
            self.assertFalse(design["tables"][1]["foreign_keys"])
            config[0]["primary_key"] = [0]
            config[1]["primary_key"] = [0]
            approved = self.validate(client, parsed, tables=config, relations=[link])
            project = self.confirm_new(client, approved["token"], "Approved keys")
            design = client.get(f"/api/projects/{project['id']}/design").json()
            self.assertEqual(len(design["tables"][1]["foreign_keys"]), 1)
            self.assertEqual(approved["row_count"], 4)

    def test_invalid_input_and_cancel(self):
        with TestClient(self.app) as client:
            parsed = self.inspect_file(client, "broken.csv", b'id,note\n1,"split\nline"\n2\n')
            final = self.validate(client, parsed, tables=drafts(parsed))
            self.assertIsNone(final["token"])
            self.assertEqual(final["errors"][0]["row"], 4)
            corrupt = client.post("/api/tabular/inspect?encoding=utf8", headers={"X-Import-Filename":"wrong.csv"}, content=b"A\n\xff")
            self.assertEqual(corrupt.status_code, 422)
            broken = client.post("/api/tabular/inspect", headers={"X-Import-Filename":"wrong.xlsx"}, content=b"not a ZIP")
            self.assertEqual(broken.status_code, 422)
            missing = self.inspect_file(client, "formula.xlsx", workbook_fixture(multi=False, missing_cache=True))
            final = self.validate(client, missing, tables=drafts(missing))
            self.assertEqual(final["errors"][0]["column"], "계산")
            self.assertIsNone(final["token"])
            no_header = self.inspect_file(client, "manual.csv", b'001;2026-04-01\n', delimiter="semicolon", header="false")
            self.assertEqual(no_header["sheets"][0]["columns"][0]["name"], "column_1")
            valid = self.validate(client, no_header, tables=drafts(no_header))
            self.assertEqual(client.delete(f"/api/tabular/{no_header['ticket']}").status_code, 204)
            stale = client.post("/api/imports/confirm", json={"token":valid["token"],"name":"Cancelled"})
            self.assertEqual(stale.status_code, 409)
            self.assertEqual(client.get("/api/projects").json(), [])

    def sample_db(self, client):
        source = b"""CREATE TABLE parent(id INTEGER PRIMARY KEY);
        CREATE TABLE entry(id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL UNIQUE,
            qty INTEGER NOT NULL CHECK(qty>=0), ref INTEGER NOT NULL REFERENCES parent(id), note TEXT DEFAULT 'pending');
        INSERT INTO parent VALUES(7); INSERT INTO entry VALUES(1,'old',2,7,'pending');
        """
        result = client.post("/api/imports/analyze", headers={"X-Import-Filename":"sample.sql"}, content=source).json()
        self.assertTrue(result["compatible"], result)
        project = self.confirm_new(client, result["token"])
        return project["id"], self.root / "project-databases" / (project["id"] + ".db")

    def test_append_selected_excel_sheet(self):
        with TestClient(self.app) as client:
            source = b"CREATE TABLE activity(id INTEGER PRIMARY KEY AUTOINCREMENT, member_id TEXT NOT NULL, event_id INTEGER NOT NULL);"
            report = client.post("/api/imports/analyze", headers={"X-Import-Filename": "empty.sql"}, content=source).json()
            project = self.confirm_new(client, report["token"])
            pid = project["id"]
            parsed = self.inspect_file(client, "activity.xlsx", workbook_fixture(), project_id=pid, table="activity")
            self.assertEqual(parsed["sheets"][1]["mapping"], ["event_id", "member_id"])
            final = self.validate(client, parsed, sheet=1, mapping=parsed["sheets"][1]["mapping"])
            response = client.post(f"/api/projects/{pid}/database/imports/{final['token']}")
            self.assertEqual(response.json()["row_count"], 2)
            rows = client.get(f"/api/projects/{pid}/database/rows/activity").json()["rows"]
            self.assertEqual(rows, [[1, "00012", 8], [2, "00012", 9]])

    def test_append_constraints_rollback_stale_revision_and_idempotence(self):
        with TestClient(self.app) as client:
            pid, path = self.sample_db(client)
            base = f"/api/projects/{pid}/database"
            invalid = self.inspect_file(client, "invalid.csv", b"id,code,qty,ref\n1,duplicate_pk,2,7\n3,old,2,7\n4,bad_qty,-1,7\n5,bad_ref,2,9\n6,,2,7\n",
                                        project_id=pid, table="entry")
            final = self.validate(client, invalid, sheet=0, mapping=invalid["sheets"][0]["mapping"])
            self.assertEqual([item["row"] for item in final["errors"]], [2,3,4,5,6], final)
            self.assertIsNone(final["token"])
            source = self.inspect_file(client, "append.csv", b"alias,qty,ref,ignore\nnew1,3,7,x\nnew2,4,7,y\n",
                                       project_id=pid, table="entry")
            self.assertEqual(source["sheets"][0]["mapping"], [None, "qty", "ref", None])
            final = self.validate(client, source, sheet=0, mapping=["code", "qty", "ref", None])
            self.assertEqual(final["row_count"], 2)
            # An external SQLite writer does not increment the app revision. Commit must still recheck.
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("INSERT INTO entry(code,qty,ref) VALUES('new2',8,7)")
            fail = client.post(base + "/imports/" + final["token"])
            self.assertEqual(fail.status_code, 409, fail.text)
            self.assertEqual(fail.json()["detail"]["errors"][0]["row"], 3)
            self.assertEqual({row[1] for row in client.get(base + "/rows/entry").json()["rows"]}, {"old", "new2"})
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("DELETE FROM entry WHERE code='new2'")
            fresh = self.validate(client, source, sheet=0, mapping=["code", "qty", "ref", None])
            client.post(base + "/rows", json={"request_id":str(uuid4()),"revision":0,"action":"insert","table":"parent",
                        "values":[{"column":"id","value":8}],"key":[]})
            self.assertEqual(client.post(base + "/imports/" + fresh["token"]).status_code, 409)
            final = self.validate(client, source, sheet=0, mapping=["code", "qty", "ref", None])
            route = base + "/imports/" + final["token"]
            applied = client.post(route)
            self.assertEqual(applied.status_code, 200, applied.text)
            self.assertEqual(client.post(route).json(), applied.json())
            rows = client.get(base + "/rows/entry").json()["rows"]
            self.assertEqual([row[1] for row in rows], ["old", "new1", "new2"])
            self.assertTrue(all(row[-1] == "pending" for row in rows))
        with TestClient(create_app(self.root / "workspace.sqlite3")) as client:
            self.assertEqual(client.post(route).json(), applied.json())
