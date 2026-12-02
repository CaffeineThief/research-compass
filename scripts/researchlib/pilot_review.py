"""Record a decision rule before observing pilot results."""
import copy
import math
from decimal import Decimal

from .literature import source_ok
from .planning import number
from .state import now
from .synthesis import text_fields


def experiment_context(candidate):
    plan = candidate.get("plan", {})
    if not isinstance(plan, dict):
        plan = {}
    return {**{key: plan.get(key) for key in ("question", "hypothesis", "minimum_experiment")},
            "design": candidate.get("design")}


def protocol_errors(protocol):
    fields = ("id", "metric", "baseline", "data_version", "controls")
    if not isinstance(protocol, dict) or text_fields(protocol, fields):
        return ["pilot_protocol: ID·지표·기준선·데이터 버전·공통 비교 조건 필요"]
    if protocol.get("direction") not in ("higher", "lower") or protocol.get("below_target") not in ("revise", "stop"):
        return ["pilot_protocol: direction은 higher/lower, below_target은 revise/stop 필요"]
    try:
        number(protocol, "minimum_delta", positive=False)
    except (ValueError, OverflowError) as exc:
        return [f"pilot_protocol.minimum_delta: {exc}"]
    return []


def result_errors(result, protocol):
    fields = ("run_id", "protocol_id", "data_version", "configuration", "notes")
    if not isinstance(result, dict) or text_fields(result, fields):
        return ["pilot_result: 실행 ID·계획 ID·데이터 버전·설정·해석 필요"]
    if not source_ok(result.get("source")):
        return ["pilot_result.source: 실제 평가 로그와 확인 위치 필요"]
    if result["protocol_id"] != protocol["id"]:
        return ["pilot_result: 등록된 사전 계획 ID와 일치해야 함"]
    if result.get("status") in ("failed", "inconclusive"):
        return []
    if result.get("status") != "measured":
        return ["pilot_result.status: measured/failed/inconclusive 필요"]
    if result["data_version"] != protocol["data_version"]:
        return ["pilot_result: 사전 계획과 다른 데이터 버전은 inconclusive로 기록"]
    for key in ("baseline_value", "candidate_value"):
        value = result.get(key)
        try:
            valid = type(value) in (int, float) and math.isfinite(value)
        except OverflowError:
            valid = False
        if not valid:
            return [f"pilot_result.{key}: 유한 수 필요"]
    return []


def pilot_review_errors(candidate):
    protocols = candidate.get("pilot_protocols", [])
    results = candidate.get("pilot_results", [])
    if not isinstance(protocols, list) or not isinstance(results, list):
        return ["파일럿 계획·결과는 배열이어야 함"]
    by_id = {}
    for protocol in protocols:
        errors = protocol_errors(protocol)
        if errors:
            return errors
        if protocol["id"] in by_id or not isinstance(protocol.get("context"), dict):
            return ["pilot_protocol: 고유 계획 ID와 당시 연구 설계 필요"]
        by_id[protocol["id"]] = protocol
    seen = set()
    for result in results:
        if not isinstance(result, dict) or not isinstance(result.get("protocol_id"), str) or result["protocol_id"] not in by_id:
            return ["pilot_result: 사전 등록된 계획 참조 필요"]
        errors = result_errors(result, by_id[result["protocol_id"]])
        if errors:
            return errors
        if result["run_id"] in seen:
            return ["pilot_result: 실행 ID 중복"]
        seen.add(result["run_id"])
    return []


def pilot_decision(candidate):
    protocols = candidate.get("pilot_protocols", [])
    if not protocols:
        return None
    protocol = protocols[-1]
    if protocol["context"] != experiment_context(candidate):
        return {"status": "stale", "protocol": protocol}
    results = candidate.get("pilot_results", [])
    result = next((r for r in reversed(results) if r["protocol_id"] == protocol["id"]), None)
    if result is None:
        return {"status": "stale" if results else "pending", "protocol": protocol}
    status = result["status"]
    if status == "measured":
        delta = Decimal(str(result["candidate_value"])) - Decimal(str(result["baseline_value"]))
        if protocol["direction"] == "lower":
            delta = -delta
        status = "continue" if delta >= Decimal(str(protocol["minimum_delta"])) else protocol["below_target"]
    return {"status": status, "protocol": protocol, "result": result}


def record_pilot_review(state, candidate_id, payload, *, result=False):
    candidate = next((c for c in state["candidates"] if c["id"] == candidate_id), None)
    if candidate is None:
        raise ValueError("후보 ID를 찾을 수 없습니다.")
    errors = pilot_review_errors(candidate)
    if errors:
        raise ValueError("; ".join(errors))
    protocols = candidate.get("pilot_protocols", [])
    key = "pilot_results" if result else "pilot_protocols"
    if result:
        if not protocols or protocols[-1]["context"] != experiment_context(candidate):
            raise ValueError("현재 질문·설계에 대응하는 파일럿 계획을 먼저 등록하세요.")
        errors = result_errors(payload, protocols[-1])
        id_key = "run_id"
    else:
        errors = protocol_errors(payload)
        id_key = "id"
    if errors:
        raise ValueError("; ".join(errors))
    record = {**payload}
    record.pop("recorded_at", None)
    if not result:
        context = experiment_context(candidate)
        if text_fields(context, ("question", "hypothesis", "minimum_experiment")):
            raise ValueError("파일럿 계획을 기록하려면 질문·가설·최소 실험이 필요합니다.")
        record["context"] = copy.deepcopy(context)
    for old in candidate.get(key, []):
        if old[id_key] == record[id_key]:
            if {k: v for k, v in old.items() if k != "recorded_at"} == record:
                return old
            raise ValueError(f"{id_key}: 이미 등록된 기록입니다. 새 ID를 사용하세요.")
    record["recorded_at"] = now()
    candidate.setdefault(key, []).append(record)
    return record
