"""Full-paper comparisons and the research directions they support."""
from .literature import doi_key, evidence_errors, valid_id_list


PAPER_COLUMNS = {
    "role": "비교 역할", "question": "연구 질문", "data_split": "데이터·분할",
    "baseline": "비교 기준", "metric": "측정 지표", "result": "원문 결과",
}
COMPARISON_SUMMARY = {
    "comparability": "직접 비교할 수 있는 범위",
    "alternative_explanation": "조건 차이와 대안 설명",
    "open_question": "남은 질문과 검증 방향",
}


def text_fields(record, fields):
    return [field for field in fields
            if not isinstance(record.get(field), str) or not record[field].strip()]


def comparison_errors(comparison, state):
    if not isinstance(comparison, dict) or not isinstance(comparison.get("papers"), list):
        return ["원문 비교는 papers 배열을 포함한 객체여야 함"]
    errors = [f"{field}: 비교 해석 필요" for field in text_fields(comparison, COMPARISON_SUMMARY)]
    papers = {paper["id"]: paper for paper in state["papers"]}
    seen_ids, seen_dois, seen_works = set(), set(), set()
    for i, row in enumerate(comparison["papers"], 1):
        label = f"논문 {i}"
        if not isinstance(row, dict):
            errors.append(f"{label}: 원문 비교 항목은 객체여야 함")
            continue
        errors.extend(f"{label}.{field}: 확인 내용이나 확인 한계 필요" for field in text_fields(row, PAPER_COLUMNS))
        method, result = row.get("method_evidence"), row.get("result_evidence")
        if not all(isinstance(ref, dict) and not text_fields(ref, ("paper_id", "version", "location")) for ref in (method, result)):
            errors.append(f"{label}: 방법과 결과에 각각 원문 ID·버전·위치 필요")
            continue
        pid = method["paper_id"]
        if (result["paper_id"], result["version"], result.get("version_id", pid)) != (pid, method["version"], method.get("version_id", pid)):
            errors.append(f"{label}: 방법과 결과는 같은 논문 버전에서 확인해야 함")
        for field, ref in (("method_evidence", method), ("result_evidence", result)):
            if ref.get("scope") != "full_text":
                errors.append(f"{label}.{field}: 전문을 읽고 확인한 근거 필요")
            else:
                errors.extend(f"{label}.{field}: {error}" for error in evidence_errors(ref, state))
        paper = papers.get(pid, {})
        doi = doi_key(paper["doi"]) if isinstance(paper.get("doi"), str) else None
        work = paper.get("work_id") if isinstance(paper.get("work_id"), str) else None
        if pid in seen_ids or doi in seen_dois or work in seen_works:
            errors.append(f"{label}: 같은 연구의 버전을 별개 비교 논문으로 셀 수 없음")
        seen_ids.add(pid)
        if doi:
            seen_dois.add(doi)
        if work:
            seen_works.add(work)
    if len(seen_ids) < 2:
        errors.append("서로 다른 논문 두 편 이상의 전문 비교 근거 필요")
    return errors


def direction_errors(candidate, required=False):
    if "direction" not in candidate and not required:
        return []
    direction = candidate.get("direction")
    if not isinstance(direction, dict):
        return ["direction: 연구 방향 ID·이름·분류 근거 필요"]
    return [f"direction.{key}: 값 필요" for key in text_fields(direction, ("id", "label", "rationale"))]


def direction_id(candidate):
    return (candidate.get("direction") or {}).get("id")


def candidate_comparison_errors(candidate, state):
    gap_ids = candidate.get("gap_ids", [])
    if not valid_id_list(gap_ids):
        return []  # gap_errors owns validation of candidate links.
    gaps = {gap["id"]: gap for gap in state["gaps"]}
    linked = [gaps[gid] for gid in gap_ids if gid in gaps]
    if not state.get("full_paper_workflow") and not any("literature_comparison" in gap for gap in linked):
        return []
    return [f"공백 {gap['id']}: {error}" for gap in linked
            for error in comparison_errors(gap.get("literature_comparison"), state)]
