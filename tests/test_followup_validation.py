import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_full_paper_workflow import compared, fixed_conditions, protocol, run_result
from test_research import ROOT
from researchlib.budget import record_search, reserve_search, review_search
from researchlib.evaluation import rank
from researchlib.output import markdown, validate
from researchlib.pilot_review import record_pilot_review
from researchlib.state import load, save


class FollowupValidationTests(unittest.TestCase):
    def check_cli(self, expected, *args):
        command = [sys.executable, str(ROOT / "scripts/research.py"), *map(str, args)]
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def test_conflict_resolution_requires_linked_full_paper_claims(self):
        state = compared()
        first, second = state["claims"]
        conflict = {"id": "TEST-K1", "summary": "TEST same split but estimates disagree",
                    "claim_ids": [first["id"], second["id"]], "status": "resolved",
                    "resolution_evidence": "Unsupported conclusion"}
        state["conflicts"].append(conflict)
        self.assertEqual(validate(state), [])
        self.assertEqual(rank(state)[0]["status"], "conditional")
        self.assertTrue(any("TEST-K1" in e for e in validate(state, final=True)))
        self.assertNotIn("Unsupported conclusion", markdown(state))
        conflict["resolution_evidence"] = {"conclusion": "TEST outcome definition differs",
                                           "claim_ids": [second["id"]], "evidence": [copy.deepcopy(first["evidence"][0])]}
        self.assertTrue(any("열람 위치" in e for e in validate(state, final=True)))
        conflict["resolution_evidence"]["evidence"] = [copy.deepcopy(second["evidence"][0])]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            conflict["resolution_evidence"]["evidence"][0]["scope"] = "partial"
            save(path, state)
            self.check_cli(0, "export", path)
            report = path.with_name("report.md")
            draft = report.read_bytes()
            self.check_cli(2, "export", path, "--final")
            self.assertEqual(report.read_bytes(), draft)
            conflict["resolution_evidence"]["evidence"][0]["scope"] = "full_text"
            save(path, state)
            self.check_cli(0, "export", path, "--final")
            self.assertIn("TEST outcome definition differs", report.read_text())
            self.assertIn("https://example.invalid/paper2#table2", report.read_text())

    def test_unresolved_conflict_with_verification_plan_stays_conditional(self):
        state = compared()
        state["conflicts"] = [{"id": "TEST-K1", "summary": "TEST results disagree",
                               "claim_ids": ["TEST-CL1", "TEST-CL2"], "status": "unresolved"}]
        self.assertTrue(any("구분 실험" in e for e in validate(state, final=True)))
        state["conflicts"][0]["verification_plan"] = "Compare both outcome definitions on one fixed split."
        self.assertEqual(validate(state, final=True), [])
        self.assertEqual(rank(state)[0]["status"], "conditional")
        self.assertIn("Compare both outcome definitions", markdown(state))

    def test_cli_scoped_zero_results_require_candidate_terms_and_limits(self):
        state = compared()
        state["search_log"][0].pop("novelty_scope")
        self.assertEqual(validate(state), [])
        self.assertTrue(any("노벨티 범위" in e for e in validate(state, final=True)))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            payload = Path(tmp) / "payload.json"
            save(path, state)
            before = path.read_bytes()
            options = ("--branch", "novelty", "--candidate", "TEST-C1", "--axis", "problem", "--anchor", "TEST ONLY")
            self.check_cli(2, "reserve-search", path, "--query", "soil chemistry", *options)
            self.assertEqual(path.read_bytes(), before)
            entry = json.loads(self.check_cli(0, "reserve-search", path, "--query", "TEST ONLY comparison", *options).stdout)
            save(payload, {"results": []})
            self.check_cli(0, "record-search", path, entry["id"], payload)
            review = {"action": "stop", "reason": "TEST scoped zero results", "unresolved_questions": [],
                      "relevant_paper_ids": [], "excluded_results": {}}
            save(payload, review)
            before = path.read_bytes()
            self.check_cli(2, "search-review", path, entry["id"], payload)
            self.assertEqual(path.read_bytes(), before)
            review["unresolved_questions"] = ["TEST other terminology not queried"]
            save(payload, review)
            self.check_cli(0, "search-review", path, entry["id"], payload)
            state = load(path)
            candidate = state["candidates"][0]
            candidate["novelty"]["search_ids"] = [entry["id"]]
            save(path, state)
            self.check_cli(0, "export", path, "--final")
            report = path.with_name("report.md").read_text()
            self.assertIn("TEST other terminology not queried", report)
            state["search_log"][-1]["query"] = "TEST ONLY changed after review"
            self.assertTrue(any("실제 실행한 질의" in e for e in validate(state, final=True)))
            state["search_log"][-1]["query"] = entry["query"]
            candidate["id"] = "TEST-C2"
            state["report"]["selected_candidate_ids"] = ["TEST-C2"]
            self.assertTrue(any("이 후보" in e for e in validate(state, final=True)))

    def test_scoped_results_need_per_hit_dispositions(self):
        state = compared()
        entry = reserve_search(state, "TEST ONLY corresponding method", "novelty", "test", 3,
                               candidate_id="TEST-C1", axes=["method"], anchors=["TEST ONLY"])
        record_search(state, entry["id"], {"results": [{"paper_id": "TEST-P1"}, {"title": "Unreviewed hit"}]})
        review = {"action": "stop", "reason": "TEST screening done", "unresolved_questions": [],
                  "relevant_paper_ids": ["TEST-P1"], "excluded_results": {}}
        with self.assertRaisesRegex(ValueError, "결과 2"):
            review_search(state, entry["id"], review)
        self.assertNotIn("review", entry)
        review["excluded_results"]["2"] = "Full text unavailable; leave the methods and results unverified"
        review_search(state, entry["id"], review)
        state["candidates"][0]["novelty"]["search_ids"] = [entry["id"]]
        self.assertEqual(validate(state, final=True), [])
        state["papers"][0]["read_evidence"]["location"] = "Changed source"
        state["papers"][0]["access"] = "partial"
        self.assertTrue(any("관련 문헌의 전문" in issue for issue in rank(state)[0]["reasons"]))

    def test_pilot_condition_and_seed_mismatches_do_not_count(self):
        variants = (("split", {"fixed_conditions": fixed_conditions(split="TEST other split")}),
                    ("checkpoint", {"fixed_conditions": fixed_conditions(checkpoint="TEST other weights")}),
                    ("code", {"fixed_conditions": fixed_conditions(code="TEST other revision")}),
                    ("evaluation", {"fixed_conditions": fixed_conditions(evaluation="TEST other metric")}),
                    ("data_version", {"data_version": "TEST other dataset"}),
                    ("seed", {"seed": 99}), ("시드 중복", {"seed": 41}))
        for label, update in variants:
            with self.subTest(label=label):
                state = compared()
                cid = state["candidates"][0]["id"]
                record_pilot_review(state, cid, protocol(required_runs=2))
                record_pilot_review(state, cid, run_result(), result=True)
                updates = {"seed": 42, **update}
                record_pilot_review(state, cid, run_result(run_id="RUN-2", **updates), result=True)
                self.assertEqual(rank(state)[0]["pilot_status"], "inconclusive")
                self.assertTrue(any("파일럿" in e for e in validate(state, final=True)))
                report = markdown(state)
                self.assertIn("RUN-2", report)
                self.assertIn(label, next(line for line in report.splitlines() if "판정 제외" in line))

    def test_comparison_distinguishes_shared_and_independent_evidence(self):
        state = compared()
        comparison = state["gaps"][0]["literature_comparison"]
        a, b = comparison["papers"]
        relation = {"paper_ids": ["TEST-P1", "TEST-P2"], "status": "shared", "shared_items": ["samples", "projects"],
                    "basis": "TEST follow-up reuses the same cohort", "evidence": [a["method_evidence"], b["method_evidence"]]}
        comparison["relationships"] = [relation]
        self.assertEqual(validate(state, final=True), [])
        report = markdown(state)
        self.assertIn("자료·과제 공유 (원자료·표본, 연구 과제)", report)
        self.assertNotIn("자료·과제 독립", report)
        b["role"] = "independent replication"
        self.assertTrue(any("비교 역할" in e for e in validate(state, final=True)))
        self.assertNotIn("independent replication", markdown(state))
        b["role"] = "replication"
        relation["status"] = "independent"
        self.assertTrue(any("공유 항목" in e for e in validate(state, final=True)))
        relation.update(shared_items=[], basis="TEST independently sampled cohorts and different tasks")
        self.assertIn("자료·과제 독립", markdown(state))
        relation["evidence"] = [a["method_evidence"]]
        self.assertTrue(any("두 논문의 전문" in e for e in validate(state, final=True)))
        comparison["relationships"] = []
        self.assertTrue(any("공유 여부 기록" in e for e in validate(state, final=True)))
