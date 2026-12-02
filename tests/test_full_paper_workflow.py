import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_research import ROOT, add_scoped_search, paper, source
from test_scope_review import scope_review
from test_workflow import complete
from researchlib.evaluation import rank, selected_candidates
from researchlib.output import bibliography, markdown, validate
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
    row = {"role": "closest", "question": "TEST common question", "data_split": "TEST split",
           "baseline": "TEST baseline", "metric": "TEST metric", "result": "TEST reported outcome",
           "relevance": "TEST splits bear on the shared question"}
    result_ref = {**second_ref, "location": "Results table 2"}
    state["claims"].append({**state["claims"][0], "id": "TEST-CL2", "evidence": [dict(result_ref)]})
    state["gaps"][0]["claim_ids"].append("TEST-CL2")
    state["gaps"][0]["literature_comparison"] = {
        "papers": [{**row, "claim_ids": ["TEST-CL1"], "method_evidence": dict(first_ref), "result_evidence": dict(first_ref)},
                   {**row, "claim_ids": ["TEST-CL2"], "role": "replication", "method_evidence": second_ref,
                    "result_evidence": result_ref}],
        "relationships": [{"paper_ids": ["TEST-P1", "TEST-P2"], "status": "unknown", "shared_items": [],
                           "basis": "TEST splits not comparable from the reported methods"}],
        "comparability": "TEST matched outcome; split differs",
        "alternative_explanation": "TEST dataset shift is a hypothesis",
        "open_question": "TEST fix the model and vary the split",
    }
    candidate = state["candidates"][0]
    candidate["direction"] = {"id": "D1", "label": "TEST shift", "rationale": "TEST shared mechanism"}
    candidate["comparison_basis"] = {"TEST-G1": {
        "question": candidate["plan"]["question"], "open_question": "TEST fix the model and vary the split",
        "rationale": "TEST isolate split effects before evaluating generalization"}}
    return state


def fixed_conditions(**updates):
    return {"split": "TEST split manifest A", "checkpoint": "TEST checkpoint A",
            "code": "TEST revision A", "evaluation": "TEST evaluation config A", **updates}


def protocol(**updates):
    return {"id": "PLAN-1", "metric": "TEST accuracy", "direction": "higher", "minimum_delta": 0.02,
            "baseline": "TEST matched baseline", "data_version": "v1", "controls": "TEST fixed split and seeds",
            "below_target": "stop", "required_runs": 1, "fixed_conditions": fixed_conditions(),
            "seeds": [41, 42], **updates}


def run_result(**updates):
    evidence = {**source(), "location": f"TEST evaluation log / {updates.get('run_id', 'RUN-1')}"}
    return {"run_id": "RUN-1", "protocol_id": "PLAN-1", "status": "measured", "data_version": "v1",
            "configuration": "TEST config revision A", "notes": "TEST small pilot only",
            "baseline_value": 0.8, "candidate_value": 0.82, "source": evidence, "seed": 41,
            "fixed_conditions": fixed_conditions(), **updates}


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
                self.assertEqual(validate(s), [])
                self.assertEqual(rank(s)[0]["status"], "conditional")
                self.assertTrue(any(expected in e for e in validate(s, final=True)))
        s = compared()
        s["papers"][1]["access"] = "partial"
        s["claims"][1]["evidence"][0]["scope"] = "partial"
        self.assertEqual(validate(s), [])
        self.assertTrue(any("실제 열람 범위" in e for e in validate(s, final=True)))

    def test_partial_novelty_evidence_is_rejected_in_new_and_legacy_sessions(self):
        for s in (compared(), complete(), {**compared(), "full_paper_workflow": False}):
            with self.subTest(flag=s.get("full_paper_workflow")):
                ref = s["candidates"][0]["novelty"]["comparison"]["method"]["evidence"][0]
                ref["scope"] = "partial"
                self.assertEqual(rank(s)[0]["status"], "conditional")
                self.assertTrue(any("노벨티 method" in e and "전문" in e for e in validate(s, final=True)))

    def test_abstract_location_scope_review_and_venue_require_full_papers(self):
        s = complete()
        s["papers"][0]["read_locations"] = [{**source(), "location": "Abstract"}]
        ref = s["claims"][0]["evidence"][0]
        ref["location"] = "Abstract"
        self.assertEqual(validate(s), [])
        self.assertTrue(any("초록" in issue for issue in validate(s, final=True)))
        self.assertNotIn(s["claims"][0]["text"], markdown(s))
        ref["location"] = source()["location"]
        candidate = s["candidates"][0]
        candidate["scope_review"] = scope_review(s)
        candidate["plan"]["question"] = candidate["scope_review"]["narrowed_question"]
        candidate["scope_review"]["evidence"][0]["scope"] = "partial"
        self.assertTrue(any("scope_review" in issue for issue in validate(s, final=True)))
        candidate["scope_review"]["evidence"][0]["scope"] = "full_text"
        s["papers"].append(paper("TEST-ABSTRACT", access="abstract_only"))
        candidate["paper_ids"].append("TEST-ABSTRACT")
        s["journals"].append({"id": "TEST-V1", "candidate_id": candidate["id"], "related_papers": ["TEST-ABSTRACT"]})
        errors = validate(s, final=True)
        self.assertTrue(any(candidate["id"] in issue and "전문" in issue for issue in errors))
        self.assertTrue(any("TEST-V1" in issue and "전문" in issue for issue in errors))
        self.assertIn("TEST-ABSTRACT (전문 확인 필요)", markdown(s))
        s["papers"][-1]["title"] = "TEST discovery only"
        for fmt in ("bib", "ris"):
            self.assertNotIn("TEST discovery only", bibliography(s, fmt))
        s["papers"][-1]["versions"] = [{**paper("TEST-PUBLISHED"), "title": "TEST full version"}]
        for fmt in ("bib", "ris"):
            self.assertIn("TEST full version", bibliography(s, fmt))
            self.assertNotIn("TEST discovery only", bibliography(s, fmt))
        candidate["paper_ids"].remove("TEST-ABSTRACT")
        s["journals"][0]["related_papers"] = ["TEST-P1"]
        self.assertEqual(validate(s, final=True), [])

    def test_read_but_unrelated_papers_cannot_fill_comparison(self):
        s = compared()
        for i, row in enumerate(s["gaps"][0]["literature_comparison"]["papers"]):
            unrelated = copy.deepcopy(s["papers"][i])
            unrelated.update(id=f"TEST-UNRELATED-{i}", title="TEST soil chemistry")
            s["papers"].append(unrelated)
            row["method_evidence"]["paper_id"] = unrelated["id"]
            row["result_evidence"]["paper_id"] = unrelated["id"]
        self.assertEqual(validate(s), [])
        self.assertEqual(rank(s)[0]["status"], "conditional")
        self.assertTrue(any("같은 버전·위치" in issue for issue in validate(s, final=True)))
        self.assertNotIn("TEST dataset shift is a hypothesis", markdown(s))

    def test_changed_question_or_comparison_requires_new_rationale(self):
        for field in ("question", "open_question"):
            with self.subTest(field=field):
                s = compared()
                c = s["candidates"][0]
                owner = c["plan"] if field == "question" else s["gaps"][0]["literature_comparison"]
                owner[field] = "TEST changed starting question"
                self.assertEqual(validate(s), [])
                self.assertTrue(any("연결 근거" in issue for issue in validate(s, final=True)))
                self.assertEqual(rank(s)[0]["status"], "conditional")
                c["comparison_basis"]["TEST-G1"][field] = owner[field]
                self.assertEqual(validate(s, final=True), [])

    def test_direction_variants_use_one_summary_slot_and_need_distinct_final_selection(self):
        s = compared()
        first = s["candidates"][0]
        for cid, direction in (("TEST-C2", "  ｄ１ "), ("TEST-C3", "D2"), ("TEST-C4", "D3")):
            variant = copy.deepcopy(first)
            variant.update(id=cid, title=cid)
            variant["direction"]["id"] = direction
            if cid == "TEST-C3":
                variant["plan"]["question"] = "TEST different question"
                variant["comparison_basis"]["TEST-G1"]["question"] = variant["plan"]["question"]
            s["candidates"].append(variant)
            add_scoped_search(s, variant)
        del s["report"]["selected_candidate_ids"]
        self.assertEqual([c["id"] for c in selected_candidates(s)], ["TEST-C1", "TEST-C3"])
        self.assertEqual(len(rank(s)), 4)
        self.assertIn("서로 다른 연구 방향: 2개", markdown(s))
        self.assertNotIn("## TEST-C2:", week_checklist(s))
        self.assertIn("TEST-C2 · D1", markdown(s))
        for cid in ("TEST-C2", "TEST-C4"):
            s["report"]["selected_candidate_ids"] = ["TEST-C1", cid]
            self.assertTrue(any("대표 후보" in e for e in validate(s, final=True)))
        s["report"]["selected_candidate_ids"] = ["TEST-C1", "TEST-C3"]
        self.assertEqual(validate(s, final=True), [])

    def test_pilot_changes_automatic_order_but_preserves_fixed_selection(self):
        s = compared()
        first = s["candidates"][0]
        other = copy.deepcopy(first)
        other["id"] = "TEST-C2"
        s["candidates"].append(other)
        add_scoped_search(s, other)
        score = rank(s)[0]["score"]
        record_pilot_review(s, other["id"], protocol())
        record_pilot_review(s, other["id"], run_result(), result=True)
        self.assertEqual([r["id"] for r in rank(s)], ["TEST-C2", "TEST-C1"])
        self.assertEqual(rank(s)[0]["pilot_status"], "continue")
        self.assertEqual(rank(s)[0]["score"], score)
        snapshot = copy.deepcopy(s)
        for artifact in (markdown(s), week_checklist(s)):
            self.assertIn("고정 선택 TEST-C1 · 현재 자동 추천 TEST-C2", artifact)
            self.assertIn("## TEST-C1:", artifact)
            self.assertNotIn("## TEST-C2:", artifact)
        self.assertEqual(s, snapshot)

    def test_pilot_uses_all_runs_with_order_independent_decision(self):
        for values, status in (((0.79, 0.83), "inconclusive"), ((0.83, 0.79), "inconclusive"),
                               ((0.79, 0.80), "stop"), ((0.82, 0.83), "continue")):
            with self.subTest(values=values):
                s = compared()
                cid = s["candidates"][0]["id"]
                record_pilot_review(s, cid, protocol(required_runs=2))
                self.assertEqual(rank(s)[0]["pilot_status"], "pending")
                record_pilot_review(s, cid, run_result(run_id="BASE-A", candidate_value=values[0]), result=True)
                self.assertEqual(rank(s)[0]["pilot_status"], "pending")
                self.assertTrue(any("파일럿" in e for e in validate(s, final=True)))
                record_pilot_review(s, cid, run_result(run_id="BASE-B", seed=42, candidate_value=values[1]), result=True)
                outcome = rank(s)[0]
                self.assertEqual(outcome["pilot_status"], status)
                self.assertEqual(outcome["status"], {"stop": "rejected", "inconclusive": "conditional", "continue": "passed"}[status])
                self.assertEqual(not validate(s, final=True), status == "continue")
                artifact = markdown(s)
                self.assertIn("BASE-A", artifact)
                self.assertIn("BASE-B", artifact)

    def test_different_run_ids_cannot_reuse_the_same_log_location(self):
        s = compared()
        cid = s["candidates"][0]["id"]
        record_pilot_review(s, cid, protocol(required_runs=2))
        first = run_result()
        record_pilot_review(s, cid, first, result=True)
        with self.assertRaisesRegex(ValueError, "같은 평가 로그"):
            record_pilot_review(s, cid, {**first, "run_id": "RUN-2"}, result=True)
        self.assertEqual(rank(s)[0]["pilot_status"], "pending")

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
        self.assertEqual(rank(s)[0]["pilot_status"], "pending")
        self.assertEqual(len(c["pilot_results"]), 2)

    def test_changed_assets_require_new_pilot_and_legacy_results_stay_visible(self):
        for kind, change in (("dataset", {"version": "TEST v2"}), ("dataset", {"split": "TEST new split"}),
                             ("checkpoint", {"version": "TEST replacement checkpoint"})):
            with self.subTest(change=change):
                s = compared()
                c = s["candidates"][0]
                assets = c["provenance"]["assets"]
                assets.append({**copy.deepcopy(assets[0]), "id": "TEST-M1", "kind": "checkpoint"})
                record_pilot_review(s, c["id"], protocol())
                record_pilot_review(s, c["id"], run_result(), result=True)
                assets.reverse()
                self.assertEqual(rank(s)[0]["pilot_status"], "continue")
                next(asset for asset in assets if asset["kind"] == kind).update(change)
                self.assertEqual(rank(s)[0]["pilot_status"], "stale")
                self.assertTrue(any("파일럿" in e for e in validate(s, final=True)))
                self.assertIn("RUN-1", markdown(s))
        s = compared()
        c = s["candidates"][0]
        record_pilot_review(s, c["id"], protocol())
        record_pilot_review(s, c["id"], run_result(), result=True)
        del c["pilot_protocols"][0]["required_runs"]
        del c["pilot_protocols"][0]["fixed_conditions"]
        del c["pilot_protocols"][0]["seeds"]
        del c["pilot_protocols"][0]["context"]["assets"]
        self.assertEqual(validate(s), [])
        self.assertEqual(rank(s)[0]["pilot_status"], "stale")
        self.assertIn("RUN-1", markdown(s))

    def test_incomplete_unselected_gap_does_not_block_cli_export(self):
        s = compared()
        gap = copy.deepcopy(s["gaps"][0])
        gap["id"] = "TEST-UNSELECTED-GAP"
        gap["literature_comparison"]["papers"].pop()
        s["gaps"].append(gap)
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            save(state_file, s)
            cli = [sys.executable, str(ROOT / "scripts/research.py"), "export", str(state_file)]
            for options in ([], ["--final"]):
                export = subprocess.run(cli + options, capture_output=True, text=True)
                self.assertEqual(export.returncode, 0, export.stdout + export.stderr)
                self.assertEqual(len(json.loads(export.stdout)), 5)
            report = state_file.with_name("report.md").read_text()
            self.assertIn("TEST-UNSELECTED-GAP", report)
            self.assertIn("두 편 이상", report)
            self.assertEqual(report.count("TEST dataset shift is a hypothesis"), 1)
            original = state_file.with_name("report.md").read_bytes()
            s["candidates"][0]["gap_ids"] = [gap["id"]]
            save(state_file, s)
            export = subprocess.run(cli + ["--final"], capture_output=True, text=True)
            self.assertEqual(export.returncode, 2)
            self.assertEqual(state_file.with_name("report.md").read_bytes(), original)

    def test_cli_presaves_plan_and_rejects_incomplete_payload_without_overwriting_state(self):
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
            save(payload_file, run_result(fixed_conditions={}))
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
