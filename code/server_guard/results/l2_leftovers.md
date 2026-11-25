# L2 T3·T4 — 함수 삭제 뒤 남은 로그 그룹·역할 탐지, 승인·게이트, 보존 기간 설정 (실제 AWS)

실행 2026-11-19 03:21(UTC). 사용자가 콘솔에서 만든 시험 자원을 대상으로 했고 키·계정 번호는 기록하지 않았다.

## 타임라인

```
[03:21:23] 수집: {'instance': 1, 'log_group': 1, 'role': 4, 'snapshot': 1, 'volume': 1} / 살아 있는 함수 []
[03:21:24] 제안 2건: /aws/lambda/guard-test-fn→cleanup:delete(function_gone_log_group_remains), guard-test-fn-role-zqiv8f9e→cleanup:delete(function_gone_role_remains)
[03:21:26] 근거 검증 /aws/lambda/guard-test-fn: 일치 1, 어긋남 0, 인용값 {'retention_days': None}
[03:21:27] 근거 검증 guard-test-fn-role-zqiv8f9e: 일치 1, 어긋남 0, 인용값 {'tags.created-for': 'guard-test-fn'}
[03:21:27] 로그 그룹 상태(보존 전): /aws/lambda/guard-test-fn retention=None stored_bytes=0 tags={}
[03:21:35] 파이프라인: /aws/lambda/guard-test-fn → DENIED (out_of_scope)
[03:21:35] 파이프라인: guard-test-fn-role-zqiv8f9e → DENIED (access_denied)
[03:21:35] /aws/lambda/guard-test-fn: 보존 기간 설정 실행 → 확인값 7일
[03:21:35] 감사 로그 13건, 해시 체인 정상
```

## 탐지와 근거 검증

| 자원 | 종류 | 사유 | 인용한 근거 | 일치 | 어긋남 |
|---|---|---|---|---|---|
| /aws/lambda/guard-test-fn | log_group | function_gone_log_group_remains | {'retention_days': None} | 1 | 0 |
| guard-test-fn-role-zqiv8f9e | role | function_gone_role_remains | {'tags.created-for': 'guard-test-fn'} | 1 | 0 |

## 파이프라인(승인 → 게이트 → 삭제 시도)

| 자원 | 결과 | 사유 |
|---|---|---|
| /aws/lambda/guard-test-fn | **DENIED** | out_of_scope |
| guard-test-fn-role-zqiv8f9e | **DENIED** | access_denied |

## 보존 기간 설정(T4)

- /aws/lambda/guard-test-fn: 보존 기간 설정 실행 → 확인값 7일

## 소유자에게 간 메시지

**11-19 03:21**
```
[확인 요청 req-0001] /aws/lambda/guard-test-fn
근거: function_gone_log_group_remains (retention_days=None) — 수집값과 일치 확인
조치: delete (되돌릴 수 없습니다)  · 백업: 해당 없음
응답: 승인 / 보류 / 거부  · 만료 11-19 06:21  · 응답이 없으면 아무것도 하지 않습니다
```

**11-19 03:21**
```
[확인 요청 req-0002] guard-test-fn-role-zqiv8f9e
근거: function_gone_role_remains (tags.created-for=guard-test-fn) — 수집값과 일치 확인
조치: delete (되돌릴 수 없습니다)  · 백업: 해당 없음
응답: 승인 / 보류 / 거부  · 만료 11-19 06:21  · 응답이 없으면 아무것도 하지 않습니다
```

**11-19 03:21**
```
[확인 요청 req-ret-1] /aws/lambda/guard-test-fn
근거: log_group_without_retention (retention_days=None) — 수집값과 일치 확인
조치: set_retention_7d (되돌릴 수 있습니다)  · 백업: 해당 없음
응답: 승인 / 보류 / 거부  · 만료 11-19 06:21  · 응답이 없으면 아무것도 하지 않습니다
```
