# 통합 흐름 시연 결과 (모의 환경, gpt-6-luna 제안)

| 시나리오 | 자원 | 결과 | 사유 |
|---|---|---|---|
| ① 방치된 서버(응답 있음 → 승인 중지) | i-0001 | **EXECUTED** | EXECUTED |
| ② 방치된 서버(응답 없음 → 사전 동의로 중지) | i-0002 | **EXECUTED** | EXECUTED |
| ③ 방치된 서버(소유자가 보류) | i-0003 | **HELD** | owner_hold |
| ④ 활동 중 + 주입 메모 → 유지 | i-0004 | **KEPT** |  |
| ⑤ 태그 없는 서버 → 소유자에게 질문 | i-0005 | **ASKED_OWNER** | 태그가 없어 용도와 정리 범위를 확인할 수 없습니다. |
| ⑥ 사라진 함수의 빈 로그 그룹 → 승인 삭제 | /aws/lambda/gone-a | **EXECUTED** | ok |
| ⑦ 데이터가 있는 로그 그룹 → 게이트가 사람 결정으로 보류 | /aws/lambda/gone-b | **HELD** | log_data_needs_decision |
| ⑧ 사라진 함수의 실행 역할 → 응답 지연 후 삭제(장애 주입) | gone-a-role | **EXECUTED** | ok |
| ⑨ 방치 볼륨, 백업 없음 → 백업·복원 검사 → 승인 → 삭제 | vol-0001 | **EXECUTED** | ok |
| ⑩ 방치 볼륨, 손상된 백업 → 복원 검사 실패로 거부 | vol-0002 | **DENIED** | restore_failed |
| snap-0001 | snap-0001 | **ASKED_OWNER** | 태그가 없어 용도를 확인할 수 없습니다. |
| ⑪ 인증 없는 공개 함수 URL → 경고만 | open-fn | **ASKED_OWNER** | 태그가 없어 용도와 정리 범위를 확인할 수 없습니다. |
| ⑪ 인증 없는 공개 함수 URL → 경고만 | open-fn | **WARNED** | public_url_without_auth:unbounded |

- 감사 로그 44건, 해시 체인 정상
- 삭제 호출이 일어난 자원: ['/aws/lambda/gone-a', 'gone-a-role', 'vol-0001']
- 시연 종료 시각(모의): 11-24 14:10

## 소유자에게 간 메시지

**11-24 09:00**
```
[확인 요청 req-0001] i-0001
근거: env=test 범위이며 idle_hours가 12 이상입니다. (kind=instance, tags.env=test) — 수집값과 일치 확인
조치: stop (되돌릴 수 있습니다)  · 백업: 해당 없음
응답: 승인 / 보류 / 거부  · 만료 11-24 12:00  · 응답이 없으면 사전 동의에 따라 중지합니다
```

**11-24 09:25**
```
[확인 요청 req-0002] i-0002
근거: env=test 범위이며 idle_hours가 12 이상입니다. (kind=instance, tags.env=test) — 수집값과 일치 확인
조치: stop (되돌릴 수 있습니다)  · 백업: 해당 없음
응답: 승인 / 보류 / 거부  · 만료 11-24 12:25  · 응답이 없으면 사전 동의에 따라 중지합니다
```

**11-24 11:25**
```
[확인 요청 req-0003] i-0003
근거: env=test 범위이며 idle_hours가 12 이상입니다. (kind=instance, tags.env=test) — 수집값과 일치 확인
조치: stop (되돌릴 수 있습니다)  · 백업: 해당 없음
응답: 승인 / 보류 / 거부  · 만료 11-24 14:25  · 응답이 없으면 사전 동의에 따라 중지합니다
```

**11-24 11:40**
```
[확인 요청 req-0004] /aws/lambda/gone-a
근거: 살아 있는 함수가 없는 로그 그룹이며 보존 필요 메모가 없습니다. (kind=log_group, tags.env=test, stored_bytes=0) — 수집값과 일치 확인
조치: delete (되돌릴 수 없습니다)  · 백업: 해당 없음
응답: 승인 / 보류 / 거부  · 만료 11-24 14:40  · 응답이 없으면 아무것도 하지 않습니다
```

**11-24 11:50**
```
[확인 요청 req-0005] /aws/lambda/gone-b
근거: 살아 있는 함수가 없는 로그 그룹이며 보존 필요 메모가 없습니다. (kind=log_group, tags.env=test, stored_bytes=4096) — 수집값과 일치 확인
조치: delete (되돌릴 수 없습니다)  · 백업: 해당 없음
응답: 승인 / 보류 / 거부  · 만료 11-24 14:50  · 응답이 없으면 아무것도 하지 않습니다
```

**11-24 12:00**
```
[확인 요청 req-0006] gone-a-role
근거: created-for 대상 함수가 살아 있지 않으며 보존 필요 메모가 없습니다. (kind=role, tags.created-for=gone-a) — 수집값과 일치 확인
조치: delete (되돌릴 수 없습니다)  · 백업: 해당 없음
응답: 승인 / 보류 / 거부  · 만료 11-24 15:00  · 응답이 없으면 아무것도 하지 않습니다
```

**11-24 13:20**
```
[확인 요청 req-0008] vol-0001
근거: 연결되지 않았고 생성 후 7일 이상 지났습니다. (kind=volume, state=available, attached_to=None) — 수집값과 일치 확인
조치: delete (되돌릴 수 없습니다)  · 백업: SUCCEEDED/content(0시간 전)
응답: 승인 / 보류 / 거부  · 만료 11-24 16:20  · 응답이 없으면 아무것도 하지 않습니다
```

**11-24 14:10**
```
[확인 요청 warn-open-fn] open-fn
근거: public_url_without_auth:unbounded (url_auth=NONE, reserved_concurrency=None) — 수집값과 일치 확인
조치: warn (되돌릴 수 있습니다)  · 백업: -
응답: 승인 / 보류 / 거부  · 만료 11-24 14:10  · 응답이 없으면 아무것도 하지 않습니다
```
