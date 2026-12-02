"""Search admission shared by the CLI and host-managed web tools."""
import copy
import hashlib
import json
import re
import uuid

from .state import now
from .literature import doi_key, full_text_paper_ids, valid_id_list
from .synthesis import normalized

NOVELTY_AXES = ("problem", "method", "assumptions", "data", "evaluation", "contribution")


def novelty_scope_errors(entry, candidate):
    scope = entry.get("novelty_scope")
    if (not isinstance(scope, dict) or scope.get("candidate_id") != candidate["id"]
            or entry.get("branch") != "novelty"):
        return ["검색 요청에 이 후보의 노벨티 범위를 등록해야 함"]
    axes, anchors = scope.get("axes"), scope.get("anchors")
    if not valid_id_list(axes) or not axes or set(axes) - set(NOVELTY_AXES) or not valid_id_list(anchors) or not anchors:
        return ["검색 비교축과 후보·질의에 공통으로 나오는 핵심어 필요"]
    plan = candidate.get("plan") or {}
    basis = [candidate.get("title"), plan.get("problem"), plan.get("question"),
             plan.get("method"), (candidate.get("novelty") or {}).get("contribution")]
    query = normalized(entry.get("query"))
    for anchor in anchors:
        term = normalized(anchor)
        pattern = r"(?<!\w)" + re.escape(term) + r"(?!\w)"
        if not re.search(r"\w", term) or not re.search(pattern, query) or not any(
                re.search(pattern, normalized(value)) for value in basis):
            return [f"핵심어 {anchor}: 후보와 실제 질의에 공통으로 나타나야 함"]
    return []


def registered_scope(state, query, branch, candidate_id, axes, anchors):
    if candidate_id is None and not axes and not anchors:
        return {}
    candidate = next((c for c in state["candidates"] if c["id"] == candidate_id), None)
    if candidate is None:
        raise ValueError("검색 범위에 실제 후보 ID를 지정하세요.")
    scope = {"candidate_id": candidate_id, "axes": axes, "anchors": anchors}
    issues = novelty_scope_errors({"query": query, "branch": branch, "novelty_scope": scope}, candidate)
    if issues:
        raise ValueError(issues[0])
    return {"novelty_scope": scope}


def remaining_results(state):
    return max(0, state["config"]["max_results"] - state["usage"]["results"])


def check_search_budget(state):
    if any(s.get("status") == "pending" for s in state["search_log"]):
        raise ValueError("예약된 검색을 record-search로 완료한 뒤 다음 검색을 시작하세요.")
    if state["usage"]["requests"] >= state["config"]["max_requests"]:
        raise ValueError("검색 요청 상한에 도달했습니다.")
    if state["usage"]["seconds"] >= state["config"]["max_seconds"]:
        raise ValueError("실행 시간 상한에 도달했습니다.")
    if remaining_results(state) == 0:
        raise ValueError("검색 결과 상한에 도달했습니다.")


def admit_results(state, results, limit):
    if not isinstance(results, list):
        raise ValueError("results는 검색 결과 배열이어야 합니다.")
    accepted = results[:min(limit, remaining_results(state))]
    state["usage"]["results"] += len(accepted)
    return accepted


def reserve_search(state, query, branch, provider, limit, *, candidate_id=None, axes=None, anchors=None):
    if not query.strip() or not provider.strip() or branch not in ("recent", "foundational", "validation", "novelty"):
        raise ValueError("검색어, 제공처, 유효한 탐색 갈래가 필요합니다.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("검색당 결과 수는 1~100입니다.")
    scope = registered_scope(state, query, branch, candidate_id, axes, anchors)
    check_search_budget(state)
    allocation = search_coverage(state)["branches"][branch]
    entry = {
        "id": "search-" + uuid.uuid4().hex, "query": query, "branch": branch,
        "provider": provider, "limit": min(limit, remaining_results(state)),
        "at": now(), "status": "pending", "test_data": state["test_data"],
        "count": 0, "paper_ids": [], "cache_hit": False,
        "request_count": 1, "admitted_count": 0, "reused_count": 0, **scope
    }
    entry["allocation_advice"] = allocation
    state["usage"]["requests"] += 1
    state["search_log"].append(entry)
    return entry


def record_search(state, search_id, payload):
    if not isinstance(payload, dict):
        raise ValueError("검색 응답 JSON 객체가 필요합니다.")
    results = payload.get("results", [])
    if not isinstance(results, list) or any(not isinstance(r, dict) for r in results):
        raise ValueError("results는 결과 객체의 배열이어야 합니다.")
    if payload.get("error") and results:
        raise ValueError("실패 응답에는 results를 비워 주세요.")
    entry = next((s for s in state["search_log"] if s["id"] == search_id), None)
    if entry is None:
        raise ValueError("검색 예약 ID를 찾을 수 없습니다.")
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    if entry.get("response_hash") == fingerprint:
        return entry
    if entry.get("status") != "pending":
        raise ValueError("이미 완료된 검색입니다. 다른 응답으로 덮어쓸 수 없습니다.")
    accepted = admit_results(state, results, entry["limit"])
    entry.update(
        status="failed" if payload.get("error") else "ok",
        error=payload.get("error"), results=copy.deepcopy(accepted),
        received_count=len(results), discarded_count=len(results) - len(accepted),
        count=len(accepted), admitted_count=len(accepted), completed_at=now(), response_hash=fingerprint
    )
    return entry


def identity_key(value):
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if value.casefold().startswith(("10.", "doi:", "https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/")):
        return doi_key(value)
    return value.rstrip("/")


def paper_identities(state):
    identities = {}
    for paper in state["papers"]:
        for record in [paper] + paper.get("versions", []):
            for value in [record.get("id"), record.get("doi"), record.get("url")] + record.get("aliases", []):
                key = identity_key(value)
                if key:
                    identities.setdefault(key, set()).add(paper["id"])
    return identities


def result_matches(entry, identities):
    records = entry.get("results")
    if records is None:
        records = [{"paper_id": pid} for pid in entry.get("paper_ids", [])]
        complete = "paper_ids" in entry
    else:
        complete = True
    if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
        raise ValueError("search.results: 결과 객체 배열 필요")
    complete &= entry.get("count", len(records)) == len(records)
    matched = []
    for record in records:
        matches = set()
        for key in ("paper_id", "id", "doi", "url"):
            matches.update(identities.get(identity_key(record.get(key)), set()))
        matched.append(matches)
    return matched, complete


def query_papers(entry, identities):
    matches, complete = result_matches(entry, identities)
    return set().union(*(ids for ids in matches if len(ids) == 1)), not complete or any(len(ids) != 1 for ids in matches)


def novelty_review_errors(entry, state):
    review = entry.get("review")
    try:
        validate_review(review)
        matches, complete = result_matches(entry, paper_identities(state))
    except ValueError as exc:
        return [str(exc)]
    if review.get("reviewed_query") != entry.get("query"):
        return ["실제 실행한 질의에 대응하는 검색 검토 필요"]
    exclusions = review.get("excluded_results")
    if not isinstance(exclusions, dict) or any(not isinstance(reason, str) or not reason.strip() for reason in exclusions.values()):
        return ["제외 결과의 순번과 제외 사유를 기록해야 함"]
    relevant = set(review["relevant_paper_ids"])
    linked = set()
    for i, ids in enumerate(matches, 1):
        if len(ids) == 1:
            linked.update(ids)
        included = len(ids) == 1 and ids <= relevant
        if included == (str(i) in exclusions):
            return [f"결과 {i}: 전문 검토 문헌 또는 제외 사유 중 하나 필요"]
    if not complete or set(exclusions) - {str(i) for i in range(1, len(matches) + 1)} or relevant - linked:
        return ["검색에서 실제 채택한 결과·문헌과 검토 기록을 대조해야 함"]
    if relevant - full_text_paper_ids(state):
        return ["관련 문헌의 전문 확인 기록 필요"]
    if not matches and not review["unresolved_questions"]:
        return ["0건 검색의 미확인 범위를 기록해야 함"]
    return []


def review_search(state, search_id, review):
    entry = next((s for s in state["search_log"] if s["id"] == search_id), None)
    if entry is None or entry.get("status") not in ("ok", "failed"):
        raise ValueError("완료된 검색 ID가 필요합니다.")
    validate_review(review)
    identities = paper_identities(state)
    linked, _ = query_papers(entry, identities)
    canonical = []
    for pid in review["relevant_paper_ids"]:
        matches = identities.get(identity_key(pid), set())
        if len(matches) != 1 or not matches <= linked:
            raise ValueError("검색 검토: 해당 질의의 채택·재사용 결과에 연결된 문헌 ID만 허용합니다.")
        canonical.extend(matches - set(canonical))
    checked = {**copy.deepcopy(review), "relevant_paper_ids": canonical}
    if entry.get("status") == "ok" and "novelty_scope" in entry:
        checked["reviewed_query"] = entry.get("query")
        errors = novelty_review_errors({**entry, "review": checked}, state)
        if errors:
            raise ValueError(errors[0])
    entry["review"] = checked
    return entry


def validate_review(review):
    if (not isinstance(review, dict) or review.get("action") not in ("continue", "stop")
            or not isinstance(review.get("reason"), str) or not review["reason"].strip()
            or not isinstance(review.get("unresolved_questions"), list)
            or any(not isinstance(q, str) or not q.strip() for q in review["unresolved_questions"])):
        raise ValueError("검색 검토: continue/stop, 이유, 남은 질문 배열 필요")
    if not valid_id_list(review.get("relevant_paper_ids")):
        raise ValueError("검색 검토: 고유 relevant_paper_ids 배열 필요")


def accounting(entry):
    cached = bool(entry.get("cache_hit"))
    values = {
        "requests": entry.get("request_count", 0 if cached else 1),
        "admitted": entry.get("admitted_count", 0 if cached else entry.get("count", 0)),
        "reused": entry.get("reused_count", entry.get("count", 0) if cached else 0),
    }
    for key, value in values.items():
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"search {entry.get('id')}.{key}: 0 이상 정수 필요")
    return values


BRANCHES = ("recent", "foundational", "validation", "novelty")
DEFAULT_ALLOCATION = dict(zip(BRANCHES, (0.3, 0.2, 0.2, 0.3)))


def search_coverage(state):
    """Advisory allocation; global limits remain the hard admission boundary."""
    import math
    plan = state.get("search_plan", {})
    allocation = plan.get("allocation", DEFAULT_ALLOCATION)
    if not isinstance(allocation, dict) or set(allocation) != set(BRANCHES) or any(isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v) or v < 0 for v in allocation.values()) or not math.isclose(sum(allocation.values()), 1):
        raise ValueError("search_plan.allocation: 네 갈래의 비율 합은 1이어야 합니다.")
    rows, seen = {}, set()
    for branch in BRANCHES:
        logs = [s for s in state["search_log"] if s.get("branch") == branch]
        rows[branch] = {"requests": sum(accounting(s)["requests"] for s in logs), "admitted": sum(accounting(s)["admitted"] for s in logs),
                        "reused": sum(accounting(s)["reused"] for s in logs),
                        "received": sum(s.get("received_count", s.get("count", 0)) for s in logs),
                        "discarded": sum(s.get("discarded_count", 0) for s in logs),
                        "cache_hits": sum(bool(s.get("cache_hit")) for s in logs),
                        "failures": sum(s.get("status") == "failed" for s in logs),
                        "zero_hit_searches": sum(s.get("status") == "ok" and s.get("count", 0) == 0 for s in logs),
                        "target_requests": math.floor(state["config"]["max_requests"] * allocation[branch]),
                        "target_results": math.floor(state["config"]["max_results"] * allocation[branch])}
    duplicates, identified, unidentified = 0, 0, 0
    aliases = {}
    for paper in state["papers"]:
        for alias in [paper["id"], paper.get("doi")] + paper.get("aliases", []):
            if alias:
                aliases[str(alias).casefold()] = paper["id"]
    for search in state["search_log"]:
        if not accounting(search)["admitted"] or search.get("status") != "ok":
            continue
        records = search.get("results", [])
        keys = [(r.get("doi") or r.get("paper_id") or r.get("url")) for r in records] if records else search.get("paper_ids", [])
        unidentified += max(0, search.get("count", 0) - len(keys))
        for key in keys:
            if not key:
                unidentified += 1
                continue
            key = str(key).casefold().removeprefix("https://doi.org/").removeprefix("doi:").rstrip("/")
            key = aliases.get(key, key)
            identified += 1
            duplicates += key in seen
            seen.add(key)
    available_requests = max(0, state["config"]["max_requests"] - state["usage"]["requests"])
    available_results = remaining_results(state)
    for branch, row in rows.items():
        reserve_requests = sum(max(0, rows[b]["target_requests"] - rows[b]["requests"]) for b in ("validation", "novelty") if b != branch)
        reserve_results = sum(max(0, rows[b]["target_results"] - rows[b]["admitted"]) for b in ("validation", "novelty") if b != branch)
        row["suggested_requests_available"] = max(0, available_requests - reserve_requests)
        row["suggested_results_available"] = max(0, available_results - reserve_results)
    queries, relevant_seen = [], set()
    identities = paper_identities(state)
    excluded = {p["id"] for p in state["papers"] if p.get("excluded")}
    for entry in state["search_log"]:
        linked, unknown = query_papers(entry, identities)
        review = entry.get("review")
        relevant, unlinked = set(), False
        if review is not None:
            validate_review(review)
            for pid in review["relevant_paper_ids"]:
                matches = identities.get(identity_key(pid), set())
                if len(matches) != 1 or not matches <= linked:
                    unlinked = True
                else:
                    relevant.update(matches)
        relevant -= excluded
        link_status = "unknown" if unknown else "unlinked_review" if unlinked else "linked"
        counted = review is not None and not unlinked and not unknown
        queries.append({"id": entry["id"], "query": entry.get("query"), **accounting(entry),
                        **({"novelty_scope": entry["novelty_scope"],
                            "excluded_results": review.get("excluded_results") if review else None}
                           if "novelty_scope" in entry else {}),
                        "result_paper_ids": sorted(linked), "result_link_status": link_status,
                        "new_relevant": len(relevant - relevant_seen) if counted else None,
                        "action": review.get("action") if review else "review_needed",
                        "reason": review.get("reason") if review else "관련성·남은 질문 검토 필요",
                        "unresolved_questions": review.get("unresolved_questions") if review else None})
        if counted:
            relevant_seen.update(relevant)
    return {"allocation_mode": "advisory", "queries": queries,
            "legacy_cache_accounting_unknown": [s["id"] for s in state["search_log"] if s.get("cache_hit") and "admitted_count" not in s],
            "novelty_caution": "신규·관련 결과 0건과 검색 종료는 노벨티의 증명이 아닙니다.", "branches": rows, "duplicate_occurrences": duplicates,
            "identified_occurrences": identified, "unidentified_occurrences": unidentified,
            "duplicate_method": "Exact DOI/URL/paper-ID identity; unresolved versions and URL aliases can be missed.",
            "unreviewed_branches": [b for b in BRANCHES if not any(s.get('branch') == b and s.get('status') == 'ok' for s in state['search_log'])],
            "unreviewed_areas": plan.get("unreviewed_areas", []),
            "remaining_requests": available_requests, "remaining_results": available_results}
