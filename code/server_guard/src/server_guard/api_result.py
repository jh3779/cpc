"""API 호출 근거를 #417 분석 결과의 형식으로 바꾸기(B-05 → B-06). 저장소를 읽지 않는다. 팀 합의 전 초안이다.

to_result(scan, ...) -> B-06(서비스 사이 관계)이 받는 결과

약속:
- 근거(`evidence`)의 번호는 공용 함수(`analysis_evidence`)로 붙인다. 위치와 이름만 적고 주소는 넣지 않는다.
- 주소는 `calls`와 `dev_proxies`에 적고 `evidence_refs`로 근거를 가리킨다. 이 두 목록은 B-06에 넘기는 중간 결과이며, 최종 결과에는 넣지 않는다.
- 근거의 `type`은 넷이다: `api_call`(요청을 보내는 줄), `api_address`(주소나 요청 객체를 정한 줄), `dev_proxy`(개발용 중계 줄), `environment_reference`(환경변수를 읽는 줄).
  앞의 셋은 팀의 이름 표(분석-결과-입출력-형식 2-2절)에 아직 없다.
- 주소가 여럿 중 하나이면 `candidates`에 모두 적는다. 어느 것으로 가는지는 실행해야 정해진다.
- `path`는 저장소 맨 위 기준이다. 서비스 폴더(`service_path`)를 앞에 붙인다.
- `coverage.complete`가 False이면 호출이 없어도 없다고 말할 수 없다.
- **`dev_proxies`는 운영에서 연결된다는 근거가 아니다.** `suspected`인 호출도 그 줄을 확인하기 전에는 근거로 쓰지 않는다.
"""
from __future__ import annotations

import re
from typing import Any

from .analysis_evidence import with_id
from .analysis_result import SCHEMA_VERSION
from .api_address import Address
from .api_origin import ENV, Origin
from .api_scan import ApiScan

MODULE = "api_evidence"
_REFUSED_PATH = re.compile(r"~|.:")                              # 팀의 형식이 상대 경로로 보지 않는 앞 글자
Item = dict[str, Any]


class _Evidence:
    """근거를 한 번만 적고 번호를 돌려준다."""

    def __init__(self, source_id: str, service_path: str) -> None:
        self.source_id, self.folder = source_id, "" if service_path in ("", ".") else service_path.strip("/") + "/"
        self.rows: dict[str, Item] = {}
        self.refused = False

    def path(self, path: str) -> str | None:
        whole = self.folder + path
        return None if _REFUSED_PATH.match(whole) else whole

    def refs(self, path: str, line: int | None, kind: str, key: str | None, end: int | None = None) -> list[str]:
        place = self.path(path)
        if place is None or line is None:
            self.refused = self.refused or place is None
            return []
        try:
            row = with_id({"source_id": self.source_id, "path": place, "line_start": line, "line_end": end or line, "type": kind, "key": key})
        except ValueError:                                       # 형식에 적을 수 없는 이름 하나 때문에 나머지를 잃지 않는다
            self.refused = True
            return []
        self.rows.setdefault(row["evidence_id"], row)
        return [row["evidence_id"]]


def to_result(scan: ApiScan, *, analysis_id: str, source_id: str, service_id: str, service_path: str = ".", revision: int = 1) -> Item:
    evidence = _Evidence(source_id, service_path)
    calls = [{
        "client": item.call.client, "method": item.call.method, "certainty": item.call.certainty, "reason": item.call.reason,
        "address": _address(item.call.address), "candidates": [_address(one) for one in item.call.candidates], "origins": [_origin(evidence, item.path, origin) for origin in item.call.origins],
        "evidence_refs": evidence.refs(item.path, item.call.line, "api_call", _name(item.call.client, item.call.method), item.call.line_end),
    } for item in scan.calls]
    proxies = [{
        "match": item.rule.match, "pattern": item.rule.pattern, "target": _address(item.rule.target), "used_in": item.rule.used_in,
        "rewrite": list(item.rule.rewrite) if item.rule.rewrite else None, "notes": list(item.rule.notes),
        "origins": [_origin(evidence, item.path, origin) for origin in item.rule.origins],
        "evidence_refs": evidence.refs(item.path, item.rule.line, "dev_proxy", item.rule.match),
    } for item in scan.proxies]
    problems = [*scan.errors, *([{"code": "unreadable", "path": None}] if evidence.refused else [])]
    errors = [{"code": problem["code"], "target_type": "service", "target_id": service_id, "module": MODULE,
               "path": evidence.path(problem["path"]) if problem["path"] else None, "retryable": False} for problem in problems]
    status = "failure" if scan.run_status == "failure" else "partial_failure" if errors else "success"
    return {
        "schema_version": SCHEMA_VERSION, "analysis_id": analysis_id, "revision": revision, "service_id": service_id,
        "run_status": status, "errors": errors, "evidence": list(evidence.rows.values()), "calls": calls, "dev_proxies": proxies,
        "coverage": {"complete": scan.complete and not errors, "files_read": scan.files_read, "tests_skipped": scan.tests_skipped,
                     "gaps": [{"code": gap["code"], "path": evidence.path(gap["path"])} for gap in scan.gaps]},
    }


def _address(address: Address | None) -> Item | None:
    return None if address is None else {"kind": address.kind, "value": address.value, "complete": address.complete, "local": address.local}


def _origin(evidence: _Evidence, path: str, origin: Origin) -> Item:
    kind = "environment_reference" if origin.kind == ENV else "api_address"
    return {"name": origin.name, "kind": origin.kind, "key": origin.key, "module": origin.module, "fallback": _address(origin.fallback),
            "reason": origin.reason, "evidence_refs": evidence.refs(origin.path or path, origin.line, kind, origin.key if origin.kind == ENV else origin.name)}


def _name(client: str, method: str | None) -> str:
    return f"{client}.{method}" if method else client
