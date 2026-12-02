import math
from .literature import (source_ok, evidence_errors, valid_id_list, validate_claims, candidate_conflict_errors,
                         claim_full_text_errors, full_text_paper_ids)
from .state import CRITERIA, GATES, candidate_stages, invalidate, now
from .planning import readiness_reasons
from .pilot_review import pilot_decision
from .synthesis import candidate_comparison_errors, direction_errors, direction_groups
from .budget import NOVELTY_AXES, novelty_review_errors, novelty_scope_errors

AXES = dict(zip(NOVELTY_AXES, ("문제", "방법", "가정", "데이터", "평가", "기여")))


def gap_errors(candidate, state):
    gap_ids = candidate.get("gap_ids", [])
    if not valid_id_list(gap_ids) or not gap_ids:
        return ["gap_ids: 후보에서 근거가 연결된 연구 공백을 지정해야 함"]
    gaps = {gap["id"]: gap for gap in state["gaps"]}
    claims = {claim["id"]: claim for claim in state["claims"]}
    errors = []
    for gid in gap_ids:
        gap = gaps.get(gid)
        if gap is None:
            errors.append(f"gap_ids: 없는 연구 공백 {gid}")
            continue
        claim_ids = gap.get("claim_ids")
        if not valid_id_list(claim_ids) or not claim_ids:
            errors.append(f"gap {gid}: 근거 주장 ID 배열 필요")
            continue
        for cid in claim_ids:
            claim = claims.get(cid)
            if claim is None:
                errors.append(f"gap {gid}: 없는 근거 주장 {cid}")
                continue
            refs = claim.get("evidence")
            if not isinstance(refs, list) or not refs or any(not isinstance(ref, dict) for ref in refs):
                errors.append(f"gap {gid} / claim {cid}: 문헌 근거 배열 필요")
                continue
            errors.extend(validate_claims({"papers": state["papers"], "claims": [claim], "conflicts": []}))
            errors.extend(f"gap {gid} / claim {cid}: {issue}" for issue in claim_full_text_errors(claim, state))
    return errors


def novelty_errors(candidate, state):
    novelty = candidate.get("novelty", {})
    errors, cited = [], set()
    searches = {s["id"]: s for s in state["search_log"]}
    search_ids = novelty.get("search_ids", [])
    checked = valid_id_list(search_ids) and bool(search_ids) and all(
        sid in searches and searches[sid].get("status") == "ok" and searches[sid].get("branch") == "novelty"
        for sid in search_ids)
    if novelty.get("status") != "distinct_within_scope" or not checked or not novelty.get("uncertainty"):
        errors.append("후보별 노벨티 재검색/비교 미완료")
    if checked:
        for sid in search_ids:
            entry = searches[sid]
            issues = novelty_scope_errors(entry, candidate) or novelty_review_errors(entry, state)
            errors.extend(f"노벨티 검색 {sid}: {issue}" for issue in issues)
    comparison = novelty.get("comparison")
    if not isinstance(comparison, dict):
        return errors + ["노벨티: 근거를 연결한 6축 비교 필요"]
    for key, korean in AXES.items():
        axis = comparison.get(key, comparison.get(korean))
        if not isinstance(axis, dict) or not axis.get("difference") or not isinstance(axis.get("evidence"), list) or not axis["evidence"]:
            errors.append(f"노벨티 {key}: 차이와 근거 위치 필요")
            continue
        read_support = False
        for ref in axis["evidence"]:
            issues = evidence_errors(ref, state, full_text=True)
            errors.extend(f"노벨티 {key}: {e}" for e in issues)
            if not issues:
                read_support = True
                cited.add(ref.get("paper_id"))
        if not read_support:
            errors.append(f"노벨티 {key}: 비교할 본문 근거 필요")
    closest = novelty.get("closest_paper_ids", [])
    if not valid_id_list(closest) or not closest or any(pid not in cited for pid in closest):
        errors.append("가장 가까운 문헌의 본문과 비교 근거 확인 필요")
    return errors


def review_errors(candidate):
    review = candidate.get("review")
    if review is None:
        return []
    if (not isinstance(review, dict) or review.get("stage") not in ("screening", "hold", "detailed")
            or not isinstance(review.get("reason"), str) or not review["reason"].strip()
            or not isinstance(review.get("next_actions"), list)
            or any(not isinstance(a, str) or not a.strip() for a in review["next_actions"])):
        return ["review: screening/hold/detailed, 판단 이유, 다음 작업 배열 필요"]
    if review["stage"] != "detailed":
        plan = candidate.get("plan", {})
        novelty = candidate.get("novelty", {})
        if not isinstance(plan, dict) or not isinstance(novelty, dict):
            return ["초기 선별: plan과 novelty 객체 형식을 먼저 확인해야 함"]
        if any(not isinstance(plan.get(k), str) or not plan[k].strip() for k in ("problem", "question")):
            return ["초기 선별: 문제·연구 질문 필요"]
        if not novelty.get("closest_paper_ids") or not review.get("main_blocker"):
            return ["초기 선별: 가장 가까운 선행 연구 ID와 핵심 장애/확인 과제 필요"]
    return []


def record_review(state, candidate_id, review):
    import copy
    candidate = next((c for c in state["candidates"] if c["id"] == candidate_id), None)
    if candidate is None:
        raise ValueError("후보 ID를 찾을 수 없습니다.")
    checked = {**candidate, "review": review}
    errors = review_errors(checked)
    if errors:
        raise ValueError("; ".join(errors))
    if candidate.get("review") == review:
        return review
    candidate.setdefault("review_history", []).append({"at": now(), "review": copy.deepcopy(review)})
    candidate["review"] = copy.deepcopy(review)
    invalidate(state, "evaluation", "검토 단계·판단 갱신: " + candidate_id, [candidate_id])
    return review


SCOPE_REVIEW_FIELDS = {
    "original_question": "원래 연구 질문", "narrowed_question": "축소 제안 질문", "reason": "축소가 필요한 이유",
    "knowledge_gain": "새로 알게 될 내용", "decision_impact": "결과가 바꿀 학술적·실용적 판단",
    "scope_loss": "잃는 범위와 원래 문제에 남는 의미", "alternative": "더 넓은 문제를 유지할 대안",
    "rationale": "축소안 유지·재설계·폐기 판단 근거"
}


def scope_review_errors(candidate):
    if "scope_review" not in candidate:
        return []
    review = candidate["scope_review"]
    if not isinstance(review, dict):
        return ["scope_review: 객체 필요"]
    errors = []
    verdict = review.get("verdict")
    if verdict not in ("pending", "retain", "revise", "discard"):
        errors.append("scope_review.verdict: pending/retain/revise/discard 필요")
    fields = ("original_question", "narrowed_question", "reason") if verdict == "pending" else SCOPE_REVIEW_FIELDS
    for field in fields:
        if not isinstance(review.get(field), str) or not review[field].strip():
            errors.append(f"scope_review.{field}: 축소 전후의 연구 가치 검토 내용 필요")
    actions = review.get("next_actions")
    if not isinstance(actions, list) or any(not isinstance(a, str) or not a.strip() for a in actions) or (verdict in ("pending", "revise") and not actions):
        errors.append("scope_review.next_actions: 다음 확인·재설계 작업 배열 필요")
    refs = review.get("evidence", [])
    if not isinstance(refs, list) or any(not isinstance(ref, dict) for ref in refs):
        errors.append("scope_review.evidence: 문헌 근거 객체 배열 필요")
    return errors


def scope_review_reasons(candidate, state):
    errors = scope_review_errors(candidate)
    if errors or "scope_review" not in candidate:
        return errors
    review = candidate["scope_review"]
    plan = candidate.get("plan")
    question = plan.get("question") if isinstance(plan, dict) else None
    if question == review["original_question"]:
        return []
    if question != review["narrowed_question"]:
        return ["scope_review: 현재 연구 질문과 축소 검토가 달라 재검토 필요"]
    if review["verdict"] != "retain":
        return ["scope_review: 유지 가치가 확인되지 않은 축소안을 최종 질문으로 채택할 수 없음"]
    read_support = False
    for ref in review.get("evidence", []):
        issues = evidence_errors(ref, state, full_text=True)
        errors.extend(f"scope_review: {issue}" for issue in issues)
        if not issues:
            read_support = True
    if not read_support:
        errors.append("scope_review: 축소 뒤 남는 연구 가치에 연결한 실제 전문 근거 필요")
    return errors


def record_scope_review(state, candidate_id, review):
    import copy
    candidate = next((c for c in state["candidates"] if c["id"] == candidate_id), None)
    if candidate is None:
        raise ValueError("후보 ID를 찾을 수 없습니다.")
    errors = scope_review_errors({"scope_review": review})
    if errors:
        raise ValueError("; ".join(errors))
    history = candidate.get("scope_review_history", [])
    if not isinstance(history, list):
        raise ValueError("scope_review_history: 검토 이력 배열 필요")
    if candidate.get("scope_review") == review:
        return review
    candidate.setdefault("scope_review_history", []).append({"at": now(), "review": copy.deepcopy(review)})
    candidate["scope_review"] = copy.deepcopy(review)
    invalidate(state, "candidates", "범위 축소 가치 검토 갱신: " + candidate_id, [candidate_id])
    return review


def evaluate(candidate, state):
    reasons, conditional, failed = [], False, False
    if any(candidate_stages(state, candidate).get(s) != "complete" for s in ("search", "analysis", "gaps", "candidates", "novelty", "evaluation")):
        conditional = True
        reasons.append("관련 단계 미완료·부분 완료 또는 변경 후 재검토 필요")
    scope_issues = scope_review_reasons(candidate, state)
    if scope_issues:
        conditional = True
        reasons.extend(scope_issues)
    synthesis_issues = (candidate_comparison_errors(candidate, state)
                        + direction_errors(candidate, required=state.get("full_paper_workflow")))
    if synthesis_issues:
        conditional = True
        reasons.extend(synthesis_issues)
    pilot = pilot_decision(candidate)
    pilot_status = pilot["status"] if pilot else None
    if pilot_status == "stop":
        failed = True
        reasons.append("파일럿이 사전에 정한 진행 기준에 미달해 이 설계를 중단")
    elif pilot_status in ("pending", "revise", "failed", "inconclusive", "stale"):
        conditional = True
        reasons.append(f"파일럿 재검토 필요: {pilot_status}")
    for name in GATES:
        gate = candidate.get("gates", {}).get(name, {})
        status = gate.get("status", "unknown")
        if status not in ("pass", "fail", "unknown"):
            raise ValueError(f"{name}: gate 상태는 pass/fail/unknown")
        if status == "fail":
            failed = True
            reasons.append(f"필수 조건 실패: {name}: {gate.get('reason', '근거 미기재')}")
        elif status != "pass" or not gate.get("reason") or not source_ok(gate.get("evidence")):
            conditional = True
            reasons.append(f"필수 조건 미확인: {name}")
    review = candidate.get("review") or {}
    if review.get("stage", "detailed") != "detailed":
        return {"id": candidate["id"], "status": "rejected" if failed else "conditional", "score": None,
                "pilot_status": pilot_status,
                "reasons": reasons + ["상세 검토 전: " + review.get("reason", "판단 기록 필요")]
                           + review_errors(candidate)}
    novelty = candidate.get("novelty", {})
    if novelty.get("status") == "duplicate":
        failed = True
        reasons.append("후보별 재검색에서 차별성 부족")
    missing = novelty_errors(candidate, state)
    if missing:
        conditional = True
        reasons.extend(missing)
    readiness = readiness_reasons(candidate, state)
    if readiness:
        conditional = True
        reasons.extend(readiness)
    missing_links = gap_errors(candidate, state)
    if missing_links:
        conditional = True
        reasons.extend(missing_links)
        if not candidate.get("gap_review"):
            reasons.append("gap_review: 근거 부족 사유와 다음 확인 작업을 기록해야 함")
    papers = full_text_paper_ids(state)
    closest = novelty.get("closest_paper_ids", [])
    if not closest or set(closest) - papers:
        conditional = True
        reasons.append("가장 가까운 선행 연구의 전문을 확인해야 함")
    unread = set(candidate.get("paper_ids", [])) - papers
    if unread:
        conditional = True
        reasons.append("후보 근거의 전문 확인 필요: " + ", ".join(sorted(unread)))
    conflicts = candidate_conflict_errors(candidate, state)
    if conflicts:
        conditional = True
        reasons.extend(conflicts)
    score, total, complete = 0, 0, True
    for name in CRITERIA:
        if state["config"]["weights"][name] == 0:
            continue
        value = candidate.get("scores", {}).get(name, {})
        n = value.get("value")
        if n is not None and (isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n) or not 0 <= n <= 5):
            raise ValueError(f"{name}: 점수는 0~5 또는 null")
        if n is None or not value.get("reason") or not value.get("uncertainty") or not source_ok(value.get("evidence")):
            complete = False
            continue
        weight = state["config"]["weights"][name]
        score += n * weight
        total += weight
    if not complete:
        conditional = True
        reasons.append("평가 점수의 근거/불확실성 미완료")
    return {"id": candidate["id"], "status": "rejected" if failed else "conditional" if conditional else "passed",
            "pilot_status": pilot_status,
            "score": round(score / total, 2) if complete and total else None, "reasons": reasons}


def rank(state):
    directions = direction_groups(state["candidates"])
    result = [{**evaluate(c, state), "direction_id": directions.get(c["id"])} for c in state["candidates"]]
    order = {"passed": 0, "conditional": 1, "rejected": 2}
    pilot_order = {"continue": 0, "pending": 2, "revise": 2, "failed": 2, "inconclusive": 2, "stale": 2}
    return sorted(result, key=lambda x: (order[x["status"]], pilot_order.get(x["pilot_status"], 1),
                                         -(x["score"] if x["score"] is not None else -1)))


def selected_candidates(state, ranking=None, *, automatic=False):
    by_id = {c["id"]: c for c in state["candidates"]}
    selection = state.get("report", {}).get("selected_candidate_ids")
    if selection is not None and not automatic:
        if not valid_id_list(selection) or set(selection) - by_id.keys():
            raise ValueError("report.selected_candidate_ids: 고유한 실제 후보 ID 배열 필요")
        return [by_id[cid] for cid in selection]
    selected, seen = [], set()
    for item in rank(state) if ranking is None else ranking:
        direction = item["direction_id"]
        if item["status"] == "rejected" or direction in seen:
            continue
        selected.append(by_id[item["id"]])
        if direction:
            seen.add(direction)
        if len(selected) == 5:
            break
    return selected


def selection_notice(state, ranking=None):
    selection = state.get("report", {}).get("selected_candidate_ids")
    if selection is None:
        return []
    ranking = rank(state) if ranking is None else ranking
    suggested = selected_candidates(state, ranking, automatic=True)
    ids = [candidate["id"] for candidate in suggested]
    if selection == ids:
        return []
    by_id = {row["id"]: row for row in ranking}
    next_ids = ", ".join(f"{cid} ({by_id[cid]['status']}, 파일럿 {by_id[cid]['pilot_status'] or '미등록'})"
                         for cid in ids)
    return [f"고정 선택 {', '.join(selection) or '없음'} · 현재 자동 추천 {next_ids or '없음'}",
            "추천과 고정 선택이 다릅니다. 후보 비교와 파일럿 결과를 확인해 선택을 갱신할 수 있습니다."]
