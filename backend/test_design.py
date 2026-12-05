import sqlite3
import unittest
from contextlib import closing

from backend.design import Batch, Design, apply_batch, validate_design


def fixture():
    return Design.model_validate(dict(tables=[
        dict(id="session", name="lesson", columns=[
            dict(id="day", name="day", type="TEXT"), dict(id="period", name="period", type="INTEGER"),
        ], primary_key=["day", "period"], checks=[dict(column="period", op=">", values=[0])]),
        dict(id="mark", name="attendance", columns=[
            dict(id="mid", name="id", type="INTEGER", unique=True),
            dict(id="mday", name="day", type="TEXT", not_null=True),
            dict(id="mperiod", name="period", type="INTEGER", not_null=True),
            dict(id="status", name="status", type="TEXT", not_null=True, default="present"),
        ], primary_key=["mid"], unique_keys=[["mday", "mperiod"]],
            checks=[dict(column="status", op="IN", values=["present", "absent"])],
            foreign_keys=[dict(id="relation", columns=["mday","mperiod"], target_table="session",
                               target_columns=["day","period"], on_delete="CASCADE")]),
    ]))


class DesignTests(unittest.TestCase):
    def test_composite_keys_defaults_checks_and_foreign_keys_in_sqlite(self):
        design = fixture()
        with closing(sqlite3.connect(":memory:")) as database:
            database.executescript(validate_design(design))
            database.execute("INSERT INTO lesson VALUES ('2026-12-03',1)")
            database.execute("INSERT INTO attendance (id,day,period) VALUES(1,'2026-12-03',1)")
            self.assertEqual(database.execute("SELECT status FROM attendance").fetchone()[0], "present")
            database.execute("INSERT INTO lesson VALUES ('2026-12-03',2)")
            for statement in (
                "INSERT INTO attendance VALUES(2,'2026-12-03',1,'absent')",
                "INSERT INTO attendance VALUES(2,'2026-12-03',2,'invalid')",
                "INSERT INTO attendance VALUES(2,'2026-12-03',2,NULL)",
                "INSERT INTO attendance VALUES(2,'2026-12-03',3,'present')",
                "INSERT INTO lesson VALUES ('2026-12-03',0)",
            ):
                with self.subTest(statement=statement), self.assertRaises(sqlite3.IntegrityError):
                    database.execute(statement)
            database.execute("DELETE FROM lesson WHERE period=1")
            self.assertEqual(database.execute("SELECT count(*) FROM attendance").fetchone()[0], 0)

    def test_invalid_edits_leave_original_untouched(self):
        design = fixture()
        previous = design.model_dump()
        edits = [
            dict(op="rename_table", table="mark", name="LESSON"),
            dict(op="edit_column", table="mark", target="status", column=dict(name="DAY")),
            dict(op="edit_column", table="mark", target="mperiod", column=dict(type="TEXT")),
            dict(op="drop_column", table="session", target="period"),
            dict(op="set_checks", table="mark", checks=[dict(column="status", op="=", values=[0])]),
            dict(op="put_fk", table="mark", target="relation", foreign_key=dict(
                columns=["mday"], target_table="session", target_columns=["day"])),
        ]
        for edit in edits:
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                apply_batch(design, Batch.model_validate(dict(operations=[edit])))
            self.assertEqual(design.model_dump(), previous)
