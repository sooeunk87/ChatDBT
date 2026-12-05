import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from fastapi.testclient import TestClient

from backend.importer import MAX_BYTES, analyze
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

    def test_unsupported_and_invalid_files(self):
        examples = [
            ("broken.db", b"SQLite format 3\x00" + b"\0" * 100),
            ("fake.sql", b"PK\x03\x04\0"),
            ("bad.sql", b"CREATE TABLE t(id INTEGER); ATTACH DATABASE 'other.db' AS other;"),
            ("bad.sql", b"CREATE TABLE t(id INTEGER, z INTEGER GENERATED ALWAYS AS (id));"),
            ("bad.sql", b"CREATE TABLE t(id INTEGER); CREATE TRIGGER x AFTER INSERT ON t BEGIN SELECT 1; END;"),
            ("bad.sql", b"-- MariaDB dump\nCREATE TABLE t(a DECIMAL(10,2));"),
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


if __name__ == "__main__":
    unittest.main()
