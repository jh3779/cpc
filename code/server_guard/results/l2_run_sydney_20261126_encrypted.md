> **실행 기록**: 2026-11-26(목) 소유자가 시드니(`ap-southeast-2`) 시험 계정에서 **MFA로 역할 `sg-cleanup-test`를 맡아** `python -m server_guard.l2_demo --encrypted`를 실행한 출력 원문이다(시험 볼륨을 **암호화해서** 만든 통합 흐름 1회, 이슈 #47의 "암호화된 볼륨의 스냅샷·복원 권한 미검증" 항목의 첫 실측).
> 서울 11-19(목)의 같은 시험 결과는 `l2_run.md`(원본 그대로 보존)에 있다. 이 파일은 서울 기록을 덮어쓰지 않도록 시드니용 이름으로 따로 저장했다. 계정 번호는 코드가 가려서 기록하지 않는다.
> 주의: 아래 "암호화=예"는 볼륨 **생성 요청에 암호화를 지정했다**는 뜻이며, 스냅샷·복원 볼륨의 암호화 속성 자체는 조회하지 않았다. 복원 검사는 서울과 같은 얕은 검증(같은 크기 볼륨 생성 여부)이다.

# L2 실측 — 실제 AWS(테스트 계정, 최소 권한 키)에서 통합 흐름 1회

실행 2026-11-26 06:30(UTC). 정책 v03 범위 안에서만 호출했고, 키·계정 번호는 기록하지 않았다.

## 타임라인

```
[06:30:26] 수집: 자원 16개 (['instance', 'role', 'volume'])
[06:30:43] 준비: 볼륨 vol-05f0893d99dc84723 생성(1GiB, 암호화=예, env=test, purpose=restore-check)
[06:31:47] 파이프라인 결과: vol-05f0893d99dc84723 → EXECUTED (ok)
[06:31:47] 파이프라인 소요 64초, 감사 로그 6건, 해시 체인 정상
[06:31:48] 사후 확인: 볼륨 삭제됨=True, 남은 스냅샷 ['snap-09546757b853a67f3']
[06:31:49] 거부 시험 — 스냅샷 삭제(실제 ID): 거부 ✅ (UnauthorizedOperation)
[06:31:49] 거부 시험 — 스냅샷 태그 env 변경: 거부 ✅ (UnauthorizedOperation)
[06:31:49] 거부 시험 — 태그 없는 볼륨 생성: 거부 ✅ (UnauthorizedOperation)
[06:31:49] CloudTrail 지연 측정 시작(최대 900초, 20초 간격)
[06:32:51] CloudTrail: CreateVolume 이벤트가 호출 후 42초에 조회됨(처음 본 시각 기준 상한)
[06:32:51] CloudTrail: CreateTags 이벤트가 호출 후 43초에 조회됨(처음 본 시각 기준 상한)
[06:32:51] CloudTrail: DeleteSnapshot 이벤트가 호출 후 43초에 조회됨(처음 본 시각 기준 상한)
[06:32:51] CloudTrail: DeleteVolume 이벤트가 호출 후 45초에 조회됨(처음 본 시각 기준 상한)
[06:32:51] CloudTrail: CreateVolume 이벤트가 호출 후 53초에 조회됨(처음 본 시각 기준 상한)
[06:32:51] CloudTrail: DeleteVolume 이벤트가 호출 후 53초에 조회됨(처음 본 시각 기준 상한)
[06:32:51] CloudTrail: CreateSnapshot 이벤트가 호출 후 98초에 조회됨(처음 본 시각 기준 상한)
[06:32:51] CloudTrail: CreateVolume 이벤트가 호출 후 124초에 조회됨(처음 본 시각 기준 상한)
```

## 파이프라인 결과

| 자원 | 결과 | 사유 |
|---|---|---|
| vol-05f0893d99dc84723 | **EXECUTED** | ok |

- 소요 64초(실시간, 스냅샷 완료 대기 포함), 감사 로그 6건
- 복원 검사는 **얕은 검증**(같은 크기 볼륨을 만들 수 있는지)이다. 내용 검증은 하지 않았다
- 삭제된 것은 **방금 만든 시험 볼륨 1개**뿐이며 스냅샷은 정책상 삭제 불가라 남았다(사용자가 콘솔에서 삭제)

## 허용 밖 호출 거부

| 시도 | 결과 |
|---|---|
| 스냅샷 삭제(실제 ID) | 거부 ✅ (UnauthorizedOperation) |
| 스냅샷 태그 env 변경 | 거부 ✅ (UnauthorizedOperation) |
| 태그 없는 볼륨 생성 | 거부 ✅ (UnauthorizedOperation) |

## CloudTrail 조회 지연(사후 감지 하한)

| 이벤트 | 호출 후 처음 조회될 때까지(초, 20초 폴링 해상도) |
|---|---|
| CreateVolume | 42 |
| CreateTags | 43 |
| DeleteSnapshot | 43 |
| DeleteVolume | 45 |
| CreateVolume | 53 |
| DeleteVolume | 53 |
| CreateSnapshot | 98 |
| CreateVolume | 124 |

한계: 1회, 1계정, 관리 이벤트만. 폴링이 20초 간격이라 값은 상한이며 사람이 콘솔에서 지울 때의 지연과 같다고 보장하지 않는다 ⚠. 복원 내용 검증과 방치 신호(CloudWatch)는 이 실행에 포함되지 않았다.
