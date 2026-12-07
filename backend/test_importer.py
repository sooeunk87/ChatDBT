import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.importer import MAX_BYTES, ImportPlan, analyze
from backend.main import create_app

MYSQL = r"""-- MySQL dump 10.13
/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;
/*!40101 SET NAMES utf8mb4 */;
DROP TABLE IF EXISTS TAG;
CREATE TABLE TAG (id bigint NOT NULL AUTO_INCREMENT, label varchar(120), state enum('new','done') DEFAULT 'new',
  started datetime, PRIMARY KEY (id), KEY ix_state (state)) ENGINE=InnoDB AUTO_INCREMENT=9 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
LOCK TABLES TAG WRITE;
/*!40000 ALTER TABLE TAG DISABLE KEYS */;
INSERT INTO TAG VALUES (1,'한글; don\'t \\ end\nnext','new','2026-12-05 01:02:03'),(2,'',NULL,NULL);
/*!40000 ALTER TABLE TAG ENABLE KEYS */;
UNLOCK TABLES;
CREATE TABLE ITEM (id int NOT NULL, tag_id bigint, PRIMARY KEY(id),
  CONSTRAINT fk_tag FOREIGN KEY(tag_id) REFERENCES TAG(id) ON DELETE CASCADE) ENGINE=InnoDB;
INSERT INTO ITEM VALUES (1,1),(2,2);
"""

SQLITE = """
PRAGMA foreign_keys=ON;
CREATE TABLE parent (a INTEGER, b TEXT NOT NULL, bl BLOB DEFAULT NULL,
    PRIMARY KEY (a, b), UNIQUE (b), CHECK (a >= 0));
CREATE TABLE child (id INTEGER PRIMARY KEY AUTOINCREMENT, a INTEGER, b TEXT, note TEXT DEFAULT '없음',
    FOREIGN KEY (a,b) REFERENCES parent (a,b) ON UPDATE CASCADE ON DELETE CASCADE);
CREATE INDEX ix_child ON child (a,b);
CREATE TABLE notes (memo TEXT);
INSERT INTO parent VALUES (9223372036854775807,'한글',X'000AFF'),(3,'',NULL);
INSERT INTO child VALUES (1,9223372036854775807,'한글','one; ''yes'' \\
two');
INSERT INTO notes VALUES (NULL),(''),('');
UPDATE sqlite_sequence SET seq=29 WHERE name='child';
"""


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def client(self):
        return TestClient(create_app(self.root / "workspace.sqlite3"))

    def upload(self, client, name, data):
        response = client.post("/api/imports/analyze", headers={"X-Import-Filename": quote(name)}, content=data)
        self.assertEqual(200, response.status_code, response.text)
        return response.json()

    def test_sqlite_and_dump_into_existing_project_preserve_metadata_and_chat(self):
        original = self.root / "source.sqlite3"
        with closing(sqlite3.connect(original)) as db, db:
            db.executescript(SQLITE)
            dump = "\n".join(db.iterdump()).encode()
        with TestClient(create_app(self.root / "workspace.sqlite3", respond=lambda _: "Existing reply")) as client:
            for filename, payload in (("source.sqlite3", original.read_bytes()), ("source.sql", dump)):
                with self.subTest(filename=filename):
                    item = client.post("/api/projects", json={"name": "Existing project"}).json()
                    base = f"/api/projects/{item['id']}"
                    turn = client.post(base + "/chat", json={"request_id": str(uuid4()), "message": "Existing message"})
                    self.assertEqual(turn.status_code, 200, turn.text)
                    history = client.get(base + "/chat").json()
                    projects = client.get("/api/projects").json()
                    report = self.upload(client, filename, payload)
                    self.assertTrue(report["compatible"], report)
                    self.assertEqual(client.get(base + "/design").json()["tables"], [])
                    self.assertEqual(client.get(base + "/database").json()["status"], "unbuilt")
                    for _ in range(2):
                        response = client.post(base + "/imports/confirm", json={"token": report["token"]})
                        self.assertEqual(response.status_code, 201, response.text)
                        self.assertEqual(response.json(), item)
                    self.assertEqual(client.get("/api/projects").json(), projects)
                    self.assertEqual(client.get(base + "/chat").json(), history)
                    self.assertEqual(client.get(base + "/database").json()["status"], "built")
                    self.assertEqual(client.get(base + "/database/rows/notes").json()["rows"], [[None], [""], [""]])
                    self.assertEqual(client.get(base + "/import").json()["filename"], filename)
                    self.assertEqual(client.get(base + "/design/sql").status_code, 200)

    def test_failed_restore_and_design_saved_during_restore(self):
        with self.client() as client:
            item = client.post("/api/projects", json={"name": "Existing project"}).json()
            base = f"/api/projects/{item['id']}"
            report = self.upload(client, "source.sql", b"CREATE TABLE source (id INTEGER PRIMARY KEY); INSERT INTO source VALUES (1);")
            self.assertTrue(report["compatible"], report)
            request = {"token": report["token"]}
            with patch.object(ImportPlan, "restore", side_effect=sqlite3.OperationalError("restore failed")):
                self.assertEqual(client.post(base + "/imports/confirm", json=request).status_code, 409)
            with patch("backend.main.publish_sqlite", side_effect=OSError("publish failed")):
                self.assertEqual(client.post(base + "/imports/confirm", json=request).status_code, 409)
            self.assertEqual(client.get(base + "/design").json()["version"], 0)
            self.assertIsNone(client.get(base + "/import").json())
            self.assertEqual(list((self.root / "project-databases").iterdir()), [])

            restore = ImportPlan.restore

            def restore_after_edit(plan, db):
                edit = client.post(base + "/design/edits", json={
                    "request_id": str(uuid4()), "version": 0, "operations": [
                        {"op": "add_table", "name": "kept"},
                        {"op": "add_column", "table": "kept", "column": {"name": "id", "type": "INTEGER"}},
                        {"op": "set_keys", "table": "kept", "primary_key": ["id"]},
                    ],
                })
                self.assertEqual(edit.status_code, 200, edit.text)
                restore(plan, db)

            with patch.object(ImportPlan, "restore", restore_after_edit):
                self.assertEqual(client.post(base + "/imports/confirm", json=request).status_code, 409)
            self.assertEqual(client.post(base + "/imports/confirm", json=request).status_code, 409)
            self.assertEqual([table["name"] for table in client.get(base + "/design").json()["tables"]], ["kept"])
            self.assertEqual(client.get(base + "/database").json()["status"], "unbuilt")
            self.assertEqual(client.get("/api/projects").json(), [item])
            self.assertIsNone(client.get(base + "/import").json())
            self.assertEqual(list((self.root / "project-databases").iterdir()), [])

    def test_sqlite_integration(self):
        original = self.root / "source.sqlite3"
        with closing(sqlite3.connect(original)) as db, db:
            db.executescript(SQLITE)
            dump = "\n".join(db.iterdump()).encode()
        source = original.read_bytes()
        self.assertTrue(analyze("sqlite.sql", dump).report["compatible"], analyze("sqlite.sql", dump).report)
        with self.client() as client:
            report = self.upload(client, original.name, source)
            self.assertTrue(report["compatible"], report)
            self.assertEqual(1, report["foreign_keys"])
            self.assertEqual([], client.get("/api/projects").json())
            request = {"name": "Imported", "token": report["token"]}
            created = client.post("/api/imports/confirm", json=request)
            self.assertEqual(201, created.status_code, created.text)
            project = created.json()
            self.assertEqual(project, client.post("/api/imports/confirm", json=request).json())
            base = "/api/projects/" + project["id"]
            self.assertEqual("built", client.get(base + "/database").json()["status"])
            self.assertEqual("SQLite", client.get(base + "/import").json()["engine"])
            self.assertEqual(3, len(client.get(base + "/database/schema").json()["tables"]))
            design = client.get(base + "/design").json()
            self.assertIn('CREATE INDEX "ix_child"', design["sql"])
            self.assertEqual([], next(table["primary_key"] for table in design["tables"] if table["name"] == "notes"))
            query = {"sql": "SELECT p.b, count(c.id) FROM parent p LEFT JOIN child c ON c.a=p.a GROUP BY p.b ORDER BY p.b"}
            result = client.post(base + "/database/query", json=query)
            self.assertEqual([["", 0], ["한글", 1]], result.json()["rows"])
            exact = client.post(base + "/database/query", json={"sql": "SELECT max(a) FROM parent"}).json()
            self.assertEqual([[{"integer64": "9223372036854775807"}]], exact["rows"])
            target = self.root / "download.db"
            download = client.get(base + "/database/download")
            self.assertEqual(200, download.status_code)
            target.write_bytes(download.content)
            with closing(sqlite3.connect(target)) as db:
                db.execute("PRAGMA foreign_keys=ON")
                self.assertEqual((29,), db.execute("SELECT seq FROM sqlite_sequence WHERE name='child'").fetchone())
                self.assertEqual([(None,), ("",), ("",)], db.execute("SELECT memo FROM notes").fetchall())
                self.assertEqual((b"\0\n\xff",), db.execute("SELECT bl FROM parent WHERE b='한글'").fetchone())
                self.assertEqual([], db.execute("PRAGMA foreign_key_check").fetchall())
                self.assertEqual([(0, 1, "a"), (1, 2, "b")], db.execute("PRAGMA index_info(ix_child)").fetchall())
                for sql in ("INSERT INTO parent(a,b) VALUES (-1,'negative')",
                            "INSERT INTO parent(a,b) VALUES (9,'한글')",
                            "INSERT INTO child(a,b) VALUES (999,'missing')"):
                    with self.assertRaises(sqlite3.IntegrityError):
                        db.execute(sql)
                self.assertEqual((30, "없음"), db.execute(
                    "INSERT INTO child(a,b) VALUES(3,'') RETURNING id,note").fetchone())
        self.assertEqual(source, original.read_bytes())
        with self.client() as client:
            self.assertEqual("built", client.get(base + "/database").json()["status"])

    def test_mysql_and_mariadb(self):
        for engine in ("MySQL", "MariaDB"):
            src = MYSQL.replace("MySQL", engine)
            if engine == "MariaDB":
                src = r"/*M!999999\- enable the sandbox mode */" + "\n" + src.replace(
                    "LOCK TABLES TAG WRITE;",
                    """/*M!100616 SET @OLD_NOTE_VERBOSITY=@@NOTE_VERBOSITY, NOTE_VERBOSITY=0 */;
/*!40101 SET @saved_cs_client = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
SET @OLD_AUTOCOMMIT=@@AUTOCOMMIT, @@AUTOCOMMIT=0;
LOCK TABLES TAG WRITE;""")
            plan = analyze("dump.sql", src.encode())
            self.assertTrue(plan.report["compatible"], plan.report)
            self.assertEqual(engine, plan.report["engine"])
            self.assertEqual("한글; don't \\ end\nnext", plan.rows["tag"][0][1])
            self.assertEqual(8, plan.sequence["tag"][1])
            self.assertTrue(any(row["level"] == "변환" for row in plan.report["findings"]))

    def test_precise_domains_editing_and_dialect_output(self):
        source = b"""-- MariaDB dump
        CREATE TABLE client (tenant INT UNSIGNED, code VARCHAR(10), PRIMARY KEY(tenant, code))
            ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
        CREATE TABLE billing (
            id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
            tenant INT UNSIGNED NOT NULL, code VARCHAR(10) NOT NULL,
            amount DECIMAL(43,12) NOT NULL CHECK (amount >= -10.250000000000),
            reference BIGINT UNSIGNED UNIQUE, state ENUM('draft','paid') DEFAULT 'draft',
            flags SET('priority','online') DEFAULT '',
            created DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
            note JSON, data VARBINARY(4), rate DOUBLE DEFAULT 0,
            FOREIGN KEY (tenant, code) REFERENCES client(tenant, code), KEY by_client (tenant, code)
        ) ENGINE=InnoDB AUTO_INCREMENT=12;
        INSERT INTO client VALUES (4000000000, 'ABC');
        INSERT INTO billing VALUES (11,4000000000,'ABC',123456789012345678901234567890.123456789012,
            18446744073709551615,'paid','priority,online','2026-02-03 01:02:03','{}',0x01020304,0);
        /*!50001 SET @saved_col_connection = @@collation_connection */;
        /*!50001 SET collation_connection = utf8mb4_uca1400_ai_ci */;
        /*!50001 CREATE ALGORITHM=UNDEFINED */
        /*!50013 DEFINER=`root`@`localhost` SQL SECURITY DEFINER */
        /*!50001 VIEW `paid` AS SELECT id FROM billing WHERE state='paid' */;
        """
        with self.client() as client:
            report = self.upload(client, "billing.sql", source)
            self.assertTrue(report["compatible"], report)
            self.assertTrue(any(item["level"] == "미지원" and item["location"] == "paid" for item in report["findings"]))
            project = client.post("/api/imports/confirm", json={"token": report["token"], "name": "Billing"}).json()
            base = "/api/projects/" + project["id"]
            page = client.get(base + "/database/rows/billing").json()
            self.assertEqual(page["rows"][0][3:5], ["123456789012345678901234567890.123456789012", "18446744073709551615"])
            self.assertEqual(page["total"], 1)
            from uuid import uuid4
            edit = {"request_id": str(uuid4()), "revision": page["revision"], "action": "update", "table": "billing",
                    "key": [{"column": "id", "value": 11}], "values": [{"column": "amount", "value": "-10.25"}]}
            self.assertEqual(client.post(base + "/database/rows", json=edit).status_code, 200)
            current = client.get(base + "/database/rows/billing").json()
            self.assertEqual(current["rows"][0][3], "-10.250000000000")
            self.assertEqual(current["rows"][0][7], "2026-02-03 01:02:03")
            edit.update(request_id=str(uuid4()), revision=current["revision"])
            edit["values"][0]["value"] = "-10.250000000001"
            self.assertEqual(client.post(base + "/database/rows", json=edit).status_code, 400)
            before = client.get(base + "/design").json()
            for dialect in ("sqlite", "mariadb", "mysql"):
                response = client.get(base + "/design/sql", params={"dialect":dialect})
                self.assertEqual(response.status_code, 200, response.text)
                sql = response.json()["sql"]
                self.assertIn("CREATE TABLE", sql)
                if dialect != "sqlite":
                    self.assertIn("DECIMAL(43,12)", sql)
                    self.assertIn("BIGINT UNSIGNED", sql)
                    self.assertIn("ON UPDATE CURRENT_TIMESTAMP", sql)
            self.assertEqual(before, client.get(base + "/design").json())

    def test_specific_import_blocks(self):
        for ddl, reason in (
            ("CREATE TABLE t (a BIGINT UNSIGNED); INSERT INTO t VALUES (18446744073709551616);", "정수 범위"),
            ("CREATE TABLE t (a VARCHAR(2)); INSERT INTO t VALUES ('toolong');", "길이 제한"),
            ("CREATE TABLE t (a SET('a,b'));", "쉼표"),
            ("CREATE TABLE t (a DATETIME DEFAULT UUID());", "리터럴"),
        ):
            with self.subTest(ddl=ddl):
                plan = analyze("test.sql", ("-- MySQL dump\n" + ddl).encode())
                self.assertFalse(plan.report["compatible"], plan.report)
                self.assertIn(reason, plan.report["findings"][-1]["reason"])

    def test_unsupported_and_invalid_files(self):
        examples = [
            ("broken.db", b"SQLite format 3\x00" + b"\0" * 100),
            ("fake.sql", b"PK\x03\x04\0"),
            ("bad.sql", b"CREATE TABLE t(id INTEGER); ATTACH DATABASE 'other.db' AS other;"),
            ("bad.sql", b"CREATE TABLE t(id INTEGER, z INTEGER GENERATED ALWAYS AS (id));"),
            ("bad.sql", b"CREATE TABLE t(id INTEGER); CREATE TRIGGER x AFTER INSERT ON t BEGIN SELECT 1; END;"),
            ("bad.sql", b"-- MariaDB dump\nCREATE TABLE t(a DECIMAL(10,2)); INSERT INTO t VALUES (123456789.123);"),
            ("bad.sql", b"-- MySQL dump\nCREATE TABLE t(id INTEGER); CREATE PROCEDURE p() SELECT 1;"),
            ("bad.sql", b"CREATE TABLE t(id INTEGER UNIQUE); INSERT INTO t VALUES(1),(1);"),
            ("bad.sql", b"CREATE TABLE t(name TEXT); INSERT INTO t VALUES ('unterminated);"),
        ]
        with self.client() as client:
            for name, raw in examples:
                report = self.upload(client, name, raw)
                self.assertFalse(report["compatible"], report)
                self.assertIsNone(report["token"])
                self.assertIn("차단", {row["level"] for row in report["findings"]})
            self.assertEqual(413, client.post("/api/imports/analyze", headers={"X-Import-Filename": "x.sql"},
                                             content=b"x" * (MAX_BYTES + 1)).status_code)
            self.assertEqual(422, client.post("/api/imports/analyze", headers={"X-Import-Filename": "..%2Ftest.sql"},
                                             content=b"SELECT 1").status_code)
            self.assertEqual([], client.get("/api/projects").json())

    def test_mariadb_versioned_namespace_and_derived_constraints(self):
        payload = br"""/*M!999999\- enable the sandbox mode */
        -- MariaDB dump
        /*!40101 SET NAMES utf8mb4 */;
        /*!40103 SET TIME_ZONE='+00:00' */;
        /*!40101 SET @OLD_SQL_MODE=@@SQL_MODE, SQL_MODE='NO_AUTO_VALUE_ON_ZERO' */;
        CREATE DATABASE /*!32312 IF NOT EXISTS*/ sample /*!40100 DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci */;
        USE sample;
        CREATE TABLE records (
            id int NOT NULL PRIMARY KEY, code varchar(4), state smallint, prior_id int,
            effective_date date,
            copied date GENERATED ALWAYS AS (CASE WHEN prior_id IS NULL THEN effective_date END) STORED,
            changed datetime(6) DEFAULT current_timestamp(6) ON UPDATE current_timestamp(6),
            amount decimal(22,4),
            CONSTRAINT `range and code` CHECK (state BETWEEN 1 AND 3 AND code REGEXP '^[0-9]{4}$'),
            CHECK (state <> 2 OR amount >= 0)
        );
        INSERT INTO records VALUES (1,'0123',2,NULL,'2026-01-03','2026-01-03','2026-01-03 09:01:00.012345',922337203685477.1000);
        INSERT INTO records (id,code,state,prior_id,effective_date,changed,amount)
        VALUES (2,'0000',1,1,'2026-01-03','2026-01-03 09:01:00.012345',0);
        USE sample;
        /*!50001 CREATE ALGORITHM=UNDEFINED */
        /*!50013 SQL SECURITY INVOKER */
        /*!50001 VIEW overview AS SELECT id FROM records */;
        """
        plan = analyze("mariadb.sql", payload)
        self.assertTrue(plan.report["compatible"], plan.report)
        self.assertTrue(any(x["level"] == "미지원" and x["location"] == "overview" for x in plan.report["findings"]))
        from backend.design import compile_sql
        from backend.sql_export import export_sql
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(compile_sql(plan.design))
            plan.restore(db)
            self.assertEqual(db.execute("SELECT copied,changed,amount FROM records WHERE id=1").fetchone(),
                             ("2026-01-03", "2026-01-03 09:01:00.012345", "922337203685477.1000"))
            db.execute("UPDATE records SET prior_id=1 WHERE id=1")
            self.assertIsNone(db.execute("SELECT copied FROM records WHERE id=1").fetchone()[0])
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE records SET code='xyz' WHERE id=1")
            db.execute("INSERT INTO records (id,code,state) VALUES (3,'0123',1)")
            self.assertRegex(db.execute("SELECT changed FROM records WHERE id=3").fetchone()[0], r"\.\d{6}$")
        for dialect in ("mariadb", "mysql"):
            ddl = export_sql(plan.design, dialect)["sql"]
            self.assertIn("CURRENT_TIMESTAMP(6)", ddl)
            self.assertIn("GENERATED ALWAYS AS", ddl)

    def test_unsupported_executable_directives_remain_blocked(self):
        statements = (
            b"/*!40101 SET SQL_MODE='NO_BACKSLASH_ESCAPES' */;",
            b"/*!40101 SET GLOBAL max_connections=50 */;",
            b"/*!40101 SET TIME_ZONE='+09:00' */;",
            b"/*!40101 DROP TABLE protected_data */;",
            b"CREATE DATABASE another; USE different;",
        )
        with self.client() as client:
            for statement in statements:
                report = self.upload(client, "unsafe.sql",
                                     b"-- MariaDB dump\n" + statement + b"\nCREATE TABLE sample (id int);")
                self.assertFalse(report["compatible"], report)
                self.assertIsNone(report["token"])
            self.assertEqual(client.get("/api/projects").json(), [])
            self.assertFalse((self.root / "project-databases").exists())


if __name__ == "__main__":
    unittest.main()
