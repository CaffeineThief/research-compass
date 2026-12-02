"""Record a decision rule before observing pilot results."""
import copy
import math
from decimal import Decimal

from .literature import source_ok
from .planning import number
from .state import now
from .synthesis import text_fields

FIXED_FIELDS = ("split", "checkpoint", "code", "evaluation")


def experiment_context(candidate):
    plan = candidate.get("plan", {})
    if not isinstance(plan, dict):
        plan = {}
    provenance = candidate.get("provenance") or {}
    if not isinstance(provenance, dict) or not isinstance(provenance.get("assets", []), list):
        raise ValueError("파일럿에 연결할 데이터·체크포인트 기록 형식을 확인하세요.")
    if any(not isinstance(asset, dict) or not isinstance(asset.get("id"), str)
           for asset in provenance.get("assets", [])):
        raise ValueError("파일럿에 연결할 데이터·체크포인트 ID를 확인하세요.")
    assets = {asset["id"]: {key: asset.get(key) for key in
                           ("kind", "name", "version", "split", "identifier_strategy", "pretraining_exposure")}
              for asset in provenance.get("assets", [])}
    return {**{key: plan.get(key) for key in ("question", "hypothesis", "minimum_experiment", "method", "evaluation_plan")},
            "design": candidate.get("design"), "assets": assets}


def protocol_errors(protocol, *, existing=False):
    fields = ("id", "metric", "baseline", "data_version", "controls")
    if not isinstance(protocol, dict) or text_fields(protocol, fields):
        return ["pilot_protocol: ID·지표·기준선·데이터 버전·공통 비교 조건 필요"]
    if protocol.get("direction") not in ("higher", "lower") or protocol.get("below_target") not in ("revise", "stop"):
        return ["pilot_protocol: direction은 higher/lower, below_target은 revise/stop 필요"]
    count = protocol.get("required_runs")
    if not (existing and "required_runs" not in protocol) and (type(count) is not int or count < 1):
        return ["pilot_protocol.required_runs: 결과 확인 전에 1 이상의 실행 수를 지정해야 함"]
    if not existing or "fixed_conditions" in protocol or "seeds" in protocol:
        fixed = protocol.get("fixed_conditions")
        seeds = protocol.get("seeds")
        if not isinstance(fixed, dict) or set(fixed) != set(FIXED_FIELDS) or text_fields(fixed, FIXED_FIELDS):
            return ["pilot_protocol.fixed_conditions: 분할·체크포인트·코드·평가 설정 식별자 필요"]
        if (count is None or not isinstance(seeds, list) or len(seeds) < count
                or any(type(seed) is not int or seed < 0 for seed in seeds) or len(set(seeds)) != len(seeds)):
            return ["pilot_protocol.seeds: 계획 횟수 이상의 고유한 비음수 정수 시드 필요"]
    try:
        number(protocol, "minimum_delta", positive=False)
    except (ValueError, OverflowError) as exc:
        return [f"pilot_protocol.minimum_delta: {exc}"]
    return []


def result_errors(result, protocol):
    fields = ("run_id", "protocol_id", "data_version", "configuration", "notes")
    if not isinstance(result, dict) or text_fields(result, fields):
        return ["pilot_result: 실행 ID·계획 ID·데이터 버전·설정·해석 필요"]
    src = result.get("source")
    if not source_ok(src) or not isinstance(src["location"], str) or not src["location"].strip():
        return ["pilot_result.source: 실제 평가 로그와 확인 위치 필요"]
    if result["protocol_id"] != protocol["id"]:
        return ["pilot_result: 등록된 사전 계획 ID와 일치해야 함"]
    if result.get("status") in ("failed", "inconclusive"):
        return []
    if result.get("status") != "measured":
        return ["pilot_result.status: measured/failed/inconclusive 필요"]
    if "fixed_conditions" in protocol:
        fixed = result.get("fixed_conditions")
        if not isinstance(fixed, dict) or set(fixed) != set(FIXED_FIELDS) or text_fields(fixed, FIXED_FIELDS):
            return ["pilot_result.fixed_conditions: 실제 사용한 분할·체크포인트·코드·평가 설정 식별자 필요"]
        if type(result.get("seed")) is not int or result["seed"] < 0:
            return ["pilot_result.seed: 실제 사용한 비음수 정수 시드 필요"]
    for key in ("baseline_value", "candidate_value"):
        value = result.get(key)
        try:
            valid = type(value) in (int, float) and math.isfinite(value)
        except OverflowError:
            valid = False
        if not valid:
            return [f"pilot_result.{key}: 유한 수 필요"]
    return []


def run_evidence_key(run):
    src = run["source"]
    return str(src.get("local_file") or src["url"]).strip(), " ".join(src["location"].split())


def pilot_review_errors(candidate):
    protocols = candidate.get("pilot_protocols", [])
    results = candidate.get("pilot_results", [])
    if not isinstance(protocols, list) or not isinstance(results, list):
        return ["파일럿 계획·결과는 배열이어야 함"]
    by_id = {}
    for protocol in protocols:
        errors = protocol_errors(protocol, existing=True)
        if errors:
            return errors
        if protocol["id"] in by_id or not isinstance(protocol.get("context"), dict):
            return ["pilot_protocol: 고유 계획 ID와 당시 연구 설계 필요"]
        by_id[protocol["id"]] = protocol
    seen, logs = set(), set()
    for result in results:
        if not isinstance(result, dict) or not isinstance(result.get("protocol_id"), str) or result["protocol_id"] not in by_id:
            return ["pilot_result: 사전 등록된 계획 참조 필요"]
        errors = result_errors(result, by_id[result["protocol_id"]])
        if errors:
            return errors
        if result["run_id"] in seen:
            return ["pilot_result: 실행 ID 중복"]
        seen.add(result["run_id"])
        if "required_runs" in by_id[result["protocol_id"]]:
            key = result["protocol_id"], run_evidence_key(result)
            if key in logs:
                return ["pilot_result: 같은 평가 로그의 같은 위치를 반복 실행으로 셀 수 없음"]
            logs.add(key)
    return []


def pilot_decision(candidate):
    protocols = candidate.get("pilot_protocols", [])
    if not protocols:
        return None
    protocol = protocols[-1]
    results = sorted((r for r in candidate.get("pilot_results", []) if r["protocol_id"] == protocol["id"]),
                     key=lambda r: r["run_id"])
    decision = {"protocol": protocol, "results": results}
    if "fixed_conditions" not in protocol or protocol["context"] != experiment_context(candidate):
        return {**decision, "status": "stale"}
    outcomes, matched, excluded = set(), {}, {}
    for run in results:
        if run["status"] != "measured":
            outcomes.add(run["status"])
            continue
        fields = [k for k in FIXED_FIELDS if run["fixed_conditions"][k] != protocol["fixed_conditions"][k]]
        if run["data_version"] != protocol["data_version"]:
            fields.append("data_version")
        if run["seed"] not in protocol["seeds"]:
            fields.append("seed")
        if fields:
            excluded[run["run_id"]] = "사전 계획과 불일치: " + ", ".join(fields)
            continue
        matched.setdefault(run["seed"], []).append(run)
    decision["excluded_runs"] = excluded
    decision["eligible_runs"] = sum(len(runs) == 1 for runs in matched.values())
    for runs in matched.values():
        if len(runs) > 1:
            for run in runs:
                excluded[run["run_id"]] = "같은 계획의 시드 중복"
            continue
        run = runs[0]
        delta = Decimal(str(run["candidate_value"])) - Decimal(str(run["baseline_value"]))
        if protocol["direction"] == "lower":
            delta = -delta
        outcomes.add("continue" if delta >= Decimal(str(protocol["minimum_delta"])) else protocol["below_target"])
    if excluded or len(outcomes) > 1:
        status = "inconclusive"
    elif outcomes in ({"failed"}, {"inconclusive"}):
        status = next(iter(outcomes))
    elif decision["eligible_runs"] < protocol["required_runs"]:
        status = "pending"
    else:
        status = next(iter(outcomes))
    return {**decision, "status": status}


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
        if not protocols or "fixed_conditions" not in protocols[-1] or protocols[-1]["context"] != experiment_context(candidate):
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
        if result and old["protocol_id"] == record["protocol_id"] and run_evidence_key(old) == run_evidence_key(record):
            raise ValueError("같은 평가 로그의 같은 위치를 반복 실행으로 셀 수 없습니다.")
    record["recorded_at"] = now()
    candidate.setdefault(key, []).append(record)
    return record
