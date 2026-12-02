import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_research import ROOT, paper, source
from test_workflow import complete
from researchlib.evaluation import rank, selected_candidates
from researchlib.output import markdown, validate
from researchlib.pilot_review import record_pilot_review
from researchlib.planning import week_checklist
from researchlib.state import save


def compared():
    state = complete()
    state["full_paper_workflow"] = True
    second = paper("TEST-P2")
    second["read_locations"] = [{**source(), "location": "Results table 2",
                                 "url": "https://example.invalid/paper2#table2"}]
    state["papers"].append(second)
    first_ref = state["claims"][0]["evidence"][0]
    second_ref = {**first_ref, "paper_id": "TEST-P2"}
    row = {"role": "가까운 선행 연구", "question": "TEST common question", "data_split": "TEST split",
           "baseline": "TEST baseline", "metric": "TEST metric", "result": "TEST reported outcome"}
    state["gaps"][0]["literature_comparison"] = {
        "papers": [{**row, "method_evidence": dict(first_ref), "result_evidence": dict(first_ref)},
                   {**row, "role": "독립 재현", "method_evidence": second_ref,
                    "result_evidence": {**second_ref, "location": "Results table 2"}}],
        "comparability": "TEST matched outcome; split differs",
        "alternative_explanation": "TEST dataset shift is a hypothesis",
        "open_question": "TEST fix the model and vary the split",
    }
    state["candidates"][0]["direction"] = {"id": "D1", "label": "TEST shift", "rationale": "TEST shared mechanism"}
    return state


def protocol(**updates):
    return {"id": "PLAN-1", "metric": "TEST accuracy", "direction": "higher", "minimum_delta": 0.02,
            "baseline": "TEST matched baseline", "data_version": "v1", "controls": "TEST fixed split and seeds",
            "below_target": "stop", **updates}


def run_result(**updates):
    return {"run_id": "RUN-1", "protocol_id": "PLAN-1", "status": "measured", "data_version": "v1",
            "configuration": "TEST config revision A", "notes": "TEST small pilot only",
            "baseline_value": 0.8, "candidate_value": 0.82, "source": source(), **updates}


class FullPaperWorkflowTests(unittest.TestCase):
    def test_comparison_required_for_final_and_displayed_when_complete(self):
        s = compared()
        self.assertEqual(validate(s, final=True), [])
        report = markdown(s)
        self.assertIn("핵심 논문 원문 비교", report)
        self.assertIn("Results table 2 · https://example.invalid/paper2#table2", report)
        self.assertIn("TEST dataset shift is a hypothesis", report)
        del s["gaps"][0]["literature_comparison"]
        self.assertEqual(validate(s), [])
        self.assertEqual(rank(s)[0]["status"], "conditional")
        self.assertTrue(any("원문 비교" in e for e in validate(s, final=True)))

    def test_comparison_rejects_unread_and_duplicate_work(self):
        for change, expected in (
            ("partial", "전문"), ("abstract", "전문"), ("unread_location", "위치"),
            ("different_version", "같은 논문 버전"), ("same_work", "같은 연구"),
        ):
            with self.subTest(change=change):
                s = compared()
                row = s["gaps"][0]["literature_comparison"]["papers"][1]
                if change in ("partial", "abstract"):
                    row["result_evidence"]["scope"] = change
                elif change == "unread_location":
                    row["result_evidence"]["location"] = "TEST not read"
                elif change == "different_version":
                    row["result_evidence"]["version"] = "different"
                else:
                    for p in s["papers"]:
                        p["work_id"] = "same project"
                self.assertTrue(any(expected in e for e in validate(s)))
        s = compared()
        s["papers"][1]["access"] = "partial"
        self.assertTrue(any("실제 열람 범위" in e for e in validate(s)))

    def test_full_paper_mode_rejects_partial_novelty_evidence_only_when_active(self):
        s = compared()
        ref = s["candidates"][0]["novelty"]["comparison"]["method"]["evidence"][0]
        ref["scope"] = "partial"
        self.assertTrue(any("노벨티 method" in e and "전문" in e for e in validate(s, final=True)))
        del s["full_paper_workflow"]
        self.assertEqual(validate(s, final=True), [])

    def test_direction_variants_use_one_summary_slot_and_need_distinct_final_selection(self):
        s = compared()
        first = s["candidates"][0]
        for cid, direction in (("TEST-C2", "D1"), ("TEST-C3", "D2")):
            variant = copy.deepcopy(first)
            variant.update(id=cid, title=cid)
            variant["direction"]["id"] = direction
            s["candidates"].append(variant)
        del s["report"]["selected_candidate_ids"]
        self.assertEqual([c["id"] for c in selected_candidates(s)], ["TEST-C1", "TEST-C3"])
        self.assertEqual(len(rank(s)), 3)
        self.assertIn("서로 다른 연구 방향: 2개", markdown(s))
        self.assertNotIn("## TEST-C2:", week_checklist(s))
        self.assertIn("TEST-C2 · D1", markdown(s))
        s["report"]["selected_candidate_ids"] = ["TEST-C1", "TEST-C2"]
        self.assertTrue(any("대표 후보" in e for e in validate(s, final=True)))
        s["report"]["selected_candidate_ids"] = ["TEST-C1", "TEST-C3"]
        self.assertEqual(validate(s, final=True), [])

    def test_pilot_changes_order_and_preserves_proposal_score(self):
        s = compared()
        first = s["candidates"][0]
        other = copy.deepcopy(first)
        other["id"] = "TEST-C2"
        s["candidates"].append(other)
        score = rank(s)[0]["score"]
        record_pilot_review(s, other["id"], protocol())
        record_pilot_review(s, other["id"], run_result(), result=True)
        self.assertEqual([r["id"] for r in rank(s)], ["TEST-C2", "TEST-C1"])
        self.assertEqual(rank(s)[0]["pilot_status"], "continue")
        self.assertEqual(rank(s)[0]["score"], score)
        record_pilot_review(s, other["id"], run_result(run_id="RUN-2", candidate_value=0.79), result=True)
        stopped = rank(s)[-1]
        self.assertEqual((stopped["id"], stopped["pilot_status"], stopped["status"]), ("TEST-C2", "stop", "rejected"))
        self.assertIn("RUN-2", markdown(s))
        s["report"]["selected_candidate_ids"] = ["TEST-C2"]
        self.assertTrue(any("탈락" in e for e in validate(s, final=True)))

    def test_lower_metric_and_changed_design_require_new_evidence(self):
        s = compared()
        c = s["candidates"][0]
        record_pilot_review(s, c["id"], protocol(direction="lower", below_target="revise"))
        record_pilot_review(s, c["id"], run_result(baseline_value=-0.8, candidate_value=-0.82), result=True)
        self.assertEqual(rank(s)[0]["pilot_status"], "continue")
        record_pilot_review(s, c["id"], run_result(run_id="RUN-2", status="inconclusive"), result=True)
        self.assertEqual(rank(s)[0]["status"], "conditional")
        self.assertTrue(any("파일럿" in e for e in validate(s, final=True)))
        c["design"]["controls"] = "TEST changed split"
        self.assertEqual(rank(s)[0]["pilot_status"], "stale")
        with self.assertRaises(ValueError):
            record_pilot_review(s, c["id"], run_result(run_id="RUN-3"), result=True)
        record_pilot_review(s, c["id"], protocol(id="PLAN-2"))
        self.assertEqual(rank(s)[0]["pilot_status"], "stale")
        self.assertEqual(len(c["pilot_results"]), 2)

    def test_cli_presaves_plan_and_rejects_mismatched_data_without_overwriting_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_file = root / "state.json"
            payload_file = root / "payload.json"
            cli = [sys.executable, str(ROOT / "scripts/research.py")]

            def call(*args):
                return subprocess.run([*cli, *map(str, args)], capture_output=True, text=True)

            self.assertEqual(call("init", root, "--topic", "TEST", "--test-data").returncode, 0)
            self.assertIs(json.loads(state_file.read_text())["full_paper_workflow"], True)
            save(state_file, compared())
            save(payload_file, run_result())
            original = state_file.read_bytes()
            self.assertEqual(call("record-pilot-result", state_file, "TEST-C1", payload_file).returncode, 2)
            self.assertEqual(state_file.read_bytes(), original)
            save(payload_file, protocol())
            self.assertEqual(call("record-pilot-protocol", state_file, "TEST-C1", payload_file).returncode, 0)
            plan_saved = state_file.read_bytes()
            save(payload_file, run_result(data_version="wrong"))
            self.assertEqual(call("record-pilot-result", state_file, "TEST-C1", payload_file).returncode, 2)
            self.assertEqual(state_file.read_bytes(), plan_saved)
            save(payload_file, run_result())
            for _ in range(2):
                self.assertEqual(call("record-pilot-result", state_file, "TEST-C1", payload_file).returncode, 0)
            state = json.loads(state_file.read_text())
            self.assertEqual(len(state["candidates"][0]["pilot_results"]), 1)
            before = state_file.read_bytes()
            export = call("export", state_file, "--final")
            self.assertEqual(export.returncode, 0, export.stdout + export.stderr)
            self.assertEqual(len(json.loads(export.stdout)), 5)
            self.assertIn("RUN-1", (root / "report.md").read_text())
            self.assertEqual(state_file.read_bytes(), before)
