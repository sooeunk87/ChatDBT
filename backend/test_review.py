import unittest
from unittest.mock import patch

from backend.design import Design, InitialDesign, initial_design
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
