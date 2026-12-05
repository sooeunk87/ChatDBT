import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend.data import DataError, ProjectData, Query, RowBatch, RowChange, RowValue
from backend.design import Batch, Design, InitialDesign, apply_batch, initial_design


def make_table(name, columns, key):
    return dict(name=name, columns=[dict(name=col, type=kind) for col, kind in columns], primary_key=key)


class DataTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = ProjectData(Path(folder.name))
        self.project = str(uuid4())
        self.template = dict(tables=[
            make_table("stock", [("room", "TEXT"), ("item", "TEXT"), ("count", "INTEGER")], ["room", "item"])
        ])
        self.design, *_ = initial_design(Design(), InitialDesign.model_validate(self.template))
        self.store.build(self.project, 1, self.design)

    def change(self, action, key=None, values=None):
        pairs = lambda items: [RowValue(column=col, value=value) for col, value in (items or {}).items()]
        return RowChange(action=action, table="stock", key=pairs(key), values=pairs(values))

    def test_atomic_build_isolation_backup_and_schema_changes(self):
        with self.assertRaises(DataError):
            self.store.build(self.project, 1, self.design)
        with self.assertRaises(DataError):
            self.store.path("../workspace")
        self.store.mutate(self.project, "test", 0, self.change("insert", values={"room": "a", "item": "book", "count": 2}))
        other = str(uuid4())
        self.store.build(other, 1, self.design)
        self.assertEqual(self.store.query(other, "SELECT * FROM stock")["rows"], [])
        bad = self.design.model_copy(deep=True)
        bad.tables[0].columns[2].type = "TEXT"
        with self.assertRaises(DataError):
            self.store.apply_design(self.project, 2, bad)
        self.assertEqual(self.store.status(self.project, 2)["status"], "outdated")
        additions, *_ = initial_design(Design(), InitialDesign.model_validate(
            dict(tables=[make_table("catalog", [("id", "INTEGER")], ["id"])])))
        updated = Design(tables=self.design.tables + additions.tables)
        self.assertEqual(self.store.apply_design(self.project, 2, updated)["status"], "built")
        output = Path(self.store.download(self.project))
        self.addCleanup(output.unlink, missing_ok=True)
        with closing(sqlite3.connect(output)) as db:
            self.assertEqual(db.execute("SELECT * FROM stock").fetchall(), [("a", "book", 2)])
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall(),
                             [("catalog",), ("stock",)])

    def test_sql_sandbox_and_preview(self):
        for sql in ["ATTACH DATABASE 'test.db' AS other", "PRAGMA query_only=OFF",
                    "SELECT * FROM _chatdbt_receipts", "SELECT load_extension('test')",
                    "SELECT 1; SELECT 2", "SELECT * FROM temp.stock", "SELECT * FROM sqlite_schema",
                    "DELETE FROM stock", "SELECT randomblob(2000000)"]:
            with self.subTest(sql=sql), self.assertRaises(DataError):
                self.store.query(self.project, sql)
        for sql in ["DELETE FROM _chatdbt_state", "INSERT INTO stock VALUES('a','x',1); DELETE FROM stock",
                    "UPDATE stock SET count=1 RETURNING count", "CREATE TABLE other (id)"]:
            with self.subTest(sql=sql), self.assertRaises(DataError):
                self.store.preview(self.project, Query(sql=sql))
        proposal = Query(sql="INSERT INTO stock VALUES('a','x',1),('a','y',2)")
        revision, preview = self.store.preview(self.project, proposal)
        self.assertEqual(preview["changed"], 2)
        self.assertEqual(self.store.page(self.project, "stock", 0, 25)["total"], 0)
        outcome = self.store.mutate(self.project, "sql", revision, proposal)
        self.assertEqual(self.store.mutate(self.project, "sql", revision, proposal), outcome)
        self.assertEqual(self.store.query(self.project, "SELECT room, SUM(count) FROM stock GROUP BY room")["rows"], [["a", 3]])

    def test_composite_key_null_and_revision(self):
        for index, item in enumerate(("x", "y")):
            self.store.mutate(self.project, item, index, self.change("insert", values={"room": "a", "item": item}))
        self.assertEqual(self.store.page(self.project, "stock", 1, 1)["rows"], [["a", "y", None]])
        incomplete = self.change("update", {"room": "a"}, {"count": 2})
        with self.assertRaises(DataError):
            self.store.preview(self.project, incomplete)
        key = {"room": "a", "item": "x"}
        update = self.change("update", key, {"count": 5})
        with self.assertRaises(DataError):
            self.store.preview(self.project, self.change("update", key, {"count": "bad"}))
        with self.assertRaises(DataError):
            self.store.mutate(self.project, "stale", 1, update)
        self.store.mutate(self.project, "update", 2, update)
        self.store.mutate(self.project, "delete", 3, self.change("delete", key))
        self.assertEqual(self.store.page(self.project, "stock", 0, 25)["rows"], [["a", "y", None]])

    def test_batch_rollback_conditional_targets_and_idempotency(self):
        rows = [self.change("insert", values={"room": "r", "item": item, "count": value})
                for item, value in [("a", 0), ("b", 0), ("c", 2)]]
        duplicate = RowBatch(synthetic=True, changes=[rows[0], rows[0]], matching=None)
        with self.assertRaises(DataError):
            self.store.preview(self.project, duplicate)
        with self.assertRaises(DataError):
            self.store.mutate(self.project, "duplicate", 0, duplicate, {})
        self.assertEqual(self.store.page(self.project, "stock", 0, 25)["total"], 0)
        insert = RowBatch(synthetic=True, changes=rows, matching=None)
        revision, test = self.store.preview(self.project, insert)
        self.assertEqual((test["matched"], test["changed"]), (3, 3))
        self.store.mutate(self.project, "seed", revision, insert, test)
        delete = RowBatch.model_validate(dict(synthetic=False, changes=[], matching=dict(
            action="delete", table="stock", where=[dict(column="count", op="=", value=0)], values=[])))
        revision, preview = self.store.preview(self.project, delete)
        self.assertEqual(preview["targets"], [[dict(column="room", value="r"), dict(column="item", value=item)] for item in ("a", "b")])
        self.assertEqual(self.store.page(self.project, "stock", 0, 25)["total"], 3)
        with self.assertRaises(DataError):
            self.store.mutate(self.project, "changed-preview", revision, delete, {**preview, "changed": 1})
        self.assertEqual(self.store.page(self.project, "stock", 0, 25)["total"], 3)
        result = self.store.mutate(self.project, "delete-batch", revision, delete, preview)
        self.assertEqual(self.store.mutate(self.project, "delete-batch", revision, delete, preview), result)
        self.assertEqual(self.store.page(self.project, "stock", 0, 25)["rows"], [["r", "c", 2]])
        compact = RowBatch.model_validate(dict(synthetic=True, changes=[], matching=None, inserts=[
            dict(table="stock", columns=["room", "item"], rows=[["q", "a"], ["q", "b"]])
        ]))
        revision, preview = self.store.preview(self.project, compact)
        self.assertEqual(preview["changed"], 2)
        self.store.mutate(self.project, "compact", revision, compact, preview)
        self.assertEqual(self.store.page(self.project, "stock", 0, 25)["total"], 3)
        too_many = RowBatch.model_validate(dict(synthetic=True, changes=[], matching=None, inserts=[
            dict(table="stock", columns=["room", "item"], rows=[["z", str(i)] for i in range(100)]),
            dict(table="stock", columns=["room", "item"], rows=[["z", "overflow"]]),
        ]))
        with self.assertRaisesRegex(DataError, "100"):
            self.store.preview(self.project, too_many)

    def test_alter_preserves_data_and_foreign_keys_and_rolls_back(self):
        child = make_table("movement", [("id", "INTEGER"), ("room", "TEXT"), ("item", "TEXT")], ["id"])
        child["foreign_keys"] = [dict(columns=["room", "item"], target_table="stock", target_columns=["room", "item"])]
        old, *_ = initial_design(Design(), InitialDesign.model_validate(dict(tables=[*self.template["tables"], child])))
        project = str(uuid4())
        self.store.build(project, 1, old)
        seed = RowBatch.model_validate(dict(synthetic=True, matching=None, changes=[
            dict(action="insert", table="stock", key=[], values=[dict(column="room", value="r"), dict(column="item", value="x")]),
            dict(action="insert", table="movement", key=[], values=[dict(column="id", value=1),
                 dict(column="room", value="r"), dict(column="item", value="x")]),
        ]))
        revision, preview = self.store.preview(project, seed)
        self.store.mutate(project, "seed", revision, seed, preview)
        edits = [dict(op="rename_table", table="stock", name="inventory"),
                 dict(op="edit_column", table="inventory", target="room", column=dict(name="section")),
                 dict(op="add_column", table="inventory", column=dict(name="active", type="INTEGER", default=1, not_null=True))]
        new, *_ = apply_batch(old, Batch.model_validate(dict(operations=edits)))
        with patch("backend.data.migration_plan", return_value=["ALTER TABLE stock RENAME TO inventory", "ALTER TABLE missing ADD COLUMN fail TEXT"]):
            with self.assertRaises(DataError):
                self.store.apply_design(project, 2, new)
        self.assertEqual(self.store.status(project, 2)["built_version"], 1)
        self.assertEqual(self.store.query(project, "SELECT room FROM stock")["rows"], [["r"]])
        self.assertEqual(self.store.apply_design(project, 2, new)["built_version"], 2)
        self.assertEqual(self.store.query(project, "SELECT section, active FROM inventory")["rows"], [["r", 1]])
        self.assertIn('REFERENCES "inventory" ("section", "item")', self.store.describe(project)["ddl"])
        with closing(sqlite3.connect(self.store.path(project))) as db:
            fk = db.execute("PRAGMA foreign_key_list(movement)").fetchall()
            self.assertEqual([(row[2], row[4]) for row in fk], [("inventory", "section"), ("inventory", "item")])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        invalid, *_ = apply_batch(new, Batch.model_validate(dict(operations=[
            dict(op="add_column", table="inventory", column=dict(name="missing_default", type="TEXT", not_null=True))])))
        with self.assertRaisesRegex(DataError, "NOT NULL"):
            self.store.apply_design(project, 3, invalid)
        self.assertEqual(self.store.status(project, 3)["built_version"], 2)
