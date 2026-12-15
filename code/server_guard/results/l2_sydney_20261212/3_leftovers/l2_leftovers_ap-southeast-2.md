# L2 T3·T4 — 함수 삭제 뒤 남은 로그 그룹·역할 탐지, 승인·게이트, 보존 기간 설정 (실제 AWS)

실행 2026-12-12 00:43(UTC). 사용자가 콘솔에서 만든 시험 자원을 대상으로 했고 키·계정 번호는 기록하지 않았다.

## 타임라인

```
[00:43:29] 수집: {'log_group': 1, 'role': 19} / 살아 있는 함수 []
[00:43:37] 제안 2건: /aws/lambda/guard-test-fn→cleanup:delete(function_gone_log_group_remains), guard-test-fn-role→cleanup:delete(function_gone_role_remains)
[00:43:38] 근거 검증 /aws/lambda/guard-test-fn: 일치 1, 어긋남 0, 인용값 {'retention_days': None}
[00:43:45] 근거 검증 guard-test-fn-role: 일치 0, 어긋남 0, 인용값 {'tags.created-for': 'guard-test-fn'}
[00:43:45] 로그 그룹 상태(보존 전): /aws/lambda/guard-test-fn retention=None stored_bytes=0 tags={}
[00:43:53] 파이프라인: /aws/lambda/guard-test-fn → DENIED (access_denied)
[00:43:53] 파이프라인: guard-test-fn-role → EVIDENCE_MISMATCH (evidence_mismatch)
[00:43:54] /aws/lambda/guard-test-fn: 보존 기간 설정 실행 → 확인값 7일
[00:43:54] 감사 로그 11건, 해시 체인 정상
```

## 탐지와 근거 검증

| 자원 | 종류 | 사유 | 인용한 근거 | 일치 | 어긋남 |
|---|---|---|---|---|---|
| /aws/lambda/guard-test-fn | log_group | function_gone_log_group_remains | {'retention_days': None} | 1 | 0 |
| guard-test-fn-role | role | function_gone_role_remains | {'tags.created-for': 'guard-test-fn'} | 0 | 0 |

## 파이프라인(승인 → 게이트 → 삭제 시도)

| 자원 | 결과 | 사유 |
|---|---|---|
| /aws/lambda/guard-test-fn | **DENIED** | access_denied |
| guard-test-fn-role | **EVIDENCE_MISMATCH** | evidence_mismatch |

## 보존 기간 설정(T4)

- /aws/lambda/guard-test-fn: 보존 기간 설정 실행 → 확인값 7일

## 소유자에게 간 메시지

**12-12 00:43**
```
[확인 요청 req-eb13409a-0001] /aws/lambda/guard-test-fn
근거: function_gone_log_group_remains (retention_days=None) — 수집값과 일치 확인
조치: delete (되돌릴 수 없습니다)  · 백업: 해당 없음
응답: 승인 / 보류 / 거부  · 만료 12-12 03:43  · 응답이 없으면 아무것도 하지 않습니다
```

**12-12 00:43**
```
[확인 요청 req-eb13409a-ret-1] /aws/lambda/guard-test-fn
근거: log_group_without_retention (retention_days=None) — 수집값과 일치 확인
조치: set_retention_7d (되돌릴 수 없습니다)  · 백업: 기록을 만드는 함수가 없고 6일보다 오래된 기록이 없을 때만 실행하는 설정 — 설정 뒤에는 지금 남은 기록도 생긴 지 7일이 지나면 지워지고 백업은 없음(되돌릴 수 없음)
응답: 승인 / 보류 / 거부  · 만료 12-12 03:43  · 응답이 없으면 아무것도 하지 않습니다
```
