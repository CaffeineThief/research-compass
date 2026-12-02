"""Full-paper comparisons and the research directions they support."""
from itertools import combinations
from unicodedata import normalize

from .literature import citation_key, doi_key, evidence_errors, valid_id_list


PAPER_COLUMNS = {
    "role": "비교 역할", "question": "연구 질문", "data_split": "데이터·분할",
    "baseline": "비교 기준", "metric": "측정 지표", "result": "원문 결과",
    "relevance": "공백과의 관계",
}
COMPARISON_SUMMARY = {
    "comparability": "직접 비교할 수 있는 범위",
    "alternative_explanation": "조건 차이와 대안 설명",
    "open_question": "남은 질문과 검증 방향",
}
PAPER_ROLES = {"closest": "가까운 선행 연구", "follow_up": "후속 연구",
               "comparison": "비교 연구", "replication": "재현 연구"}
PAPER_RELATIONS = {"shared": "자료·과제 공유", "independent": "자료·과제 독립", "unknown": "독립성 미확인"}
SHARED_ITEMS = {"samples": "원자료·표본", "splits": "분할", "projects": "연구 과제"}


def text_fields(record, fields):
    return [field for field in fields
            if not isinstance(record.get(field), str) or not record[field].strip()]


def comparison_row_errors(row, gap, state):
    if not isinstance(row, dict):
        return ["원문 비교 항목은 객체여야 함"]
    errors = [f"{field}: 확인 내용이나 확인 한계 필요" for field in text_fields(row, PAPER_COLUMNS)]
    if isinstance(row.get("role"), str) and row["role"] not in PAPER_ROLES:
        errors.append("비교 역할은 closest/follow_up/comparison/replication 중 하나 필요")
    method, result = row.get("method_evidence"), row.get("result_evidence")
    refs = (method, result)
    if not all(isinstance(ref, dict) and not text_fields(ref, ("paper_id", "version", "location")) for ref in refs):
        return errors + ["방법과 결과에 각각 원문 ID·버전·위치 필요"]
    if citation_key(method)[:3] != citation_key(result)[:3]:
        errors.append("방법과 결과는 같은 논문 버전에서 확인해야 함")
    for field, ref in zip(("method_evidence", "result_evidence"), refs):
        errors.extend(f"{field}: {issue}" for issue in evidence_errors(ref, state, full_text=True))
    ids = row.get("claim_ids")
    if not valid_id_list(ids) or not ids or any(cid not in (gap.get("claim_ids") or []) for cid in ids):
        return errors + ["연구 공백에 연결된 근거 주장 ID 필요"]
    claims = {claim["id"]: claim for claim in state["claims"]}
    for cid in ids:
        evidence = claims.get(cid, {}).get("evidence", [])
        if not any(citation_key(ref) in (citation_key(method), citation_key(result))
                   and not evidence_errors(ref, state, full_text=True) for ref in evidence):
            errors.append(f"주장 {cid}: 이 비교 행과 같은 버전·위치의 전문 근거 필요")
    return errors


def relationship_errors(comparison, versions, state):
    records = comparison.get("relationships", [])
    if not isinstance(records, list):
        return ["논문 관계는 relationships 배열로 기록해야 함"]
    errors, seen = [], set()
    for i, relation in enumerate(records, 1):
        label = f"논문 관계 {i}"
        ids = relation.get("paper_ids") if isinstance(relation, dict) else None
        if not valid_id_list(ids) or len(ids) != 2 or set(ids) - versions.keys():
            errors.append(f"{label}: 비교가 확인된 서로 다른 두 논문 ID 필요")
            continue
        pair = frozenset(ids)
        if pair in seen:
            errors.append(f"{label}: 같은 논문 쌍의 관계 중복")
        seen.add(pair)
        status, shared = relation.get("status"), relation.get("shared_items")
        if (not isinstance(status, str) or status not in PAPER_RELATIONS or text_fields(relation, ("basis",))
                or not valid_id_list(shared) or set(shared) - SHARED_ITEMS.keys() or bool(shared) != (status == "shared")):
            errors.append(f"{label}: 관계 상태·공유 항목·판단 근거 필요")
            continue
        refs = relation.get("evidence", [])
        if not isinstance(refs, list) or any(not isinstance(ref, dict) for ref in refs):
            errors.append(f"{label}: 전문 근거 객체 배열 필요")
            continue
        cited = set()
        for ref in refs:
            pid = ref.get("paper_id")
            if not isinstance(pid, str) or pid not in pair or citation_key(ref)[:3] != versions[pid]:
                errors.append(f"{label}: 비교에서 확인한 같은 논문 버전 필요")
                continue
            issues = evidence_errors(ref, state, full_text=True)
            errors.extend(f"{label}: {issue}" for issue in issues)
            if not issues:
                cited.add(pid)
        if status != "unknown" and cited != pair:
            errors.append(f"{label}: 공유·독립 판단에 두 논문의 전문 근거 필요")
    for a, b in combinations(versions, 2):
        if frozenset((a, b)) not in seen:
            errors.append(f"논문 관계 {a} / {b}: 표본·분할·과제 공유 여부 기록 필요")
    return errors


def comparison_errors(gap, state):
    comparison = gap.get("literature_comparison")
    if not isinstance(comparison, dict) or not isinstance(comparison.get("papers"), list):
        return ["원문 비교는 papers 배열을 포함한 객체여야 함"]
    errors = [f"{field}: 비교 해석 필요" for field in text_fields(comparison, COMPARISON_SUMMARY)]
    papers = {paper["id"]: paper for paper in state["papers"]}
    versions, seen_dois, seen_works = {}, set(), set()
    for i, row in enumerate(comparison["papers"], 1):
        label = f"논문 {i}"
        issues = comparison_row_errors(row, gap, state)
        errors.extend(f"{label}: {issue}" for issue in issues)
        if issues:
            continue
        pid = row["method_evidence"]["paper_id"]
        paper = papers.get(pid, {})
        doi = doi_key(paper["doi"]) if isinstance(paper.get("doi"), str) else None
        work = paper.get("work_id") if isinstance(paper.get("work_id"), str) else None
        if pid in versions or doi in seen_dois or work in seen_works:
            errors.append(f"{label}: 같은 연구의 버전을 별개 비교 논문으로 셀 수 없음")
        versions[pid] = citation_key(row["method_evidence"])[:3]
        if doi:
            seen_dois.add(doi)
        if work:
            seen_works.add(work)
    if len(versions) < 2:
        errors.append("서로 다른 논문 두 편 이상의 전문 비교 근거 필요")
    errors.extend(relationship_errors(comparison, versions, state))
    return errors


def direction_errors(candidate, required=False):
    if "direction" not in candidate and not required:
        return []
    direction = candidate.get("direction")
    if not isinstance(direction, dict):
        return ["direction: 연구 방향 ID·이름·분류 근거 필요"]
    return [f"direction.{key}: 값 필요" for key in text_fields(direction, ("id", "label", "rationale"))]


def normalized(value):
    return " ".join(normalize("NFKC", value).casefold().split()) if isinstance(value, str) else ""


def direction_groups(candidates):
    groups, aliases, questions, labels = {}, {}, {}, {}
    for candidate in candidates:
        raw_id = (candidate.get("direction") or {}).get("id")
        direction = normalized(raw_id)
        if not direction:
            continue
        labels.setdefault(direction, " ".join(normalize("NFKC", raw_id).split()))
        groups[candidate["id"]] = direction
        plan = candidate.get("plan", {})
        signature = tuple(normalized(plan.get(key)) for key in ("question", "expected_contribution"))
        if all(signature):
            first = questions.setdefault(signature, direction)
            while first in aliases:
                first = aliases[first]
            while direction in aliases:
                direction = aliases[direction]
            if first != direction:
                aliases[direction] = first
    for cid, direction in groups.items():
        while direction in aliases:
            direction = aliases[direction]
        groups[cid] = labels[direction]
    return groups


def candidate_comparison_errors(candidate, state):
    gap_ids = candidate.get("gap_ids", [])
    if not valid_id_list(gap_ids):
        return []  # gap_errors owns validation of candidate links.
    gaps = {gap["id"]: gap for gap in state["gaps"]}
    linked = [gaps[gid] for gid in gap_ids if gid in gaps]
    if not state.get("full_paper_workflow") and not any("literature_comparison" in gap for gap in linked):
        return []
    errors = []
    basis = candidate.get("comparison_basis")
    for gap in linked:
        gid = gap["id"]
        issues = comparison_errors(gap, state)
        errors.extend(f"공백 {gid}: {issue}" for issue in issues)
        if issues:
            continue
        link = basis.get(gid) if isinstance(basis, dict) else None
        if not isinstance(link, dict) or text_fields(link, ("question", "open_question", "rationale")):
            errors.append(f"공백 {gid}: 원문 비교에서 남은 질문이 후보 질문에 어떻게 이어지는지 기록 필요")
        elif (normalized(link["question"]) != normalized(candidate.get("plan", {}).get("question"))
              or normalized(link["open_question"]) != normalized(gap["literature_comparison"]["open_question"])):
            errors.append(f"공백 {gid}: 비교 또는 연구 질문이 바뀌어 연결 근거를 다시 검토해야 함")
    return errors
