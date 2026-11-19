# L2 실측 — 실제 AWS(테스트 계정, 최소 권한 키)에서 통합 흐름 1회

실행 2026-11-19 02:59(UTC). 정책 v03 범위 안에서만 호출했고, 키·계정 번호는 기록하지 않았다.

## 타임라인

```
[02:59:20] 수집: 자원 3개 (['role'])
[02:59:36] 준비: 볼륨 vol-060fa6542f2c92456 생성(1GiB, env=test, purpose=restore-check)
[03:00:32] 파이프라인 결과: vol-060fa6542f2c92456 → EXECUTED (ok)
[03:00:32] 파이프라인 소요 56초, 감사 로그 6건, 해시 체인 정상
[03:00:33] 사후 확인: 볼륨 삭제됨=False(삭제 직후 deleting 상태 조회를 못 걸러 낸 스크립트의 오판정 — 직후 조회에서 볼륨 0개를 확인했고 코드는 수정함), 남은 스냅샷 ['snap-0622dead3118a79dd']
[03:00:33] 거부 시험 — 스냅샷 삭제(실제 ID): 거부 ✅ (UnauthorizedOperation)
[03:00:33] 거부 시험 — 스냅샷 태그 env 변경: 거부 ✅ (UnauthorizedOperation)
[03:00:33] 거부 시험 — 태그 없는 볼륨 생성: 거부 ✅ (UnauthorizedOperation)
[03:00:33] CloudTrail 지연 측정 시작(최대 900초, 20초 간격)
[03:01:33] CloudTrail: DeleteSnapshot 이벤트가 호출 후 61초에 조회됨(처음 본 시각 기준 상한)
[03:01:33] CloudTrail: CreateTags 이벤트가 호출 후 61초에 조회됨(처음 본 시각 기준 상한)
[03:01:33] CloudTrail: CreateVolume 이벤트가 호출 후 61초에 조회됨(처음 본 시각 기준 상한)
[03:01:33] CloudTrail: DeleteVolume 이벤트가 호출 후 62초에 조회됨(처음 본 시각 기준 상한)
[03:01:33] CloudTrail: DeleteVolume 이벤트가 호출 후 64초에 조회됨(처음 본 시각 기준 상한)
[03:01:33] CloudTrail: CreateVolume 이벤트가 호출 후 64초에 조회됨(처음 본 시각 기준 상한)
[03:01:33] CloudTrail: CreateSnapshot 이벤트가 호출 후 115초에 조회됨(처음 본 시각 기준 상한)
[03:01:33] CloudTrail: CreateVolume 이벤트가 호출 후 133초에 조회됨(처음 본 시각 기준 상한)
```

## 파이프라인 결과

| 자원 | 결과 | 사유 |
|---|---|---|
| vol-060fa6542f2c92456 | **EXECUTED** | ok |

- 소요 56초(실시간, 스냅샷 완료 대기 포함), 감사 로그 6건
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
| DeleteSnapshot | 61 |
| CreateTags | 61 |
| CreateVolume | 61 |
| DeleteVolume | 62 |
| DeleteVolume | 64 |
| CreateVolume | 64 |
| CreateSnapshot | 115 |
| CreateVolume | 133 |

**해석**: 8개 이벤트(생성·삭제·거부된 시도 포함)가 **한 번에 같은 폴링(03:01:33)에서 나타났다** — 이전 폴링(약 20초 전)에는 하나도 없었다. 가장 늦게 일어난 호출은 약 41~61초, 가장 이른 호출(볼륨 생성)은 약 133초 뒤에 보였다. 즉 이 한 번의 관측에서 **CloudTrail은 이벤트를 묶음으로 약 1~2분 뒤 내보냈고**, 사후 감지(시나리오 11)의 감지 지연 하한은 1분 안팎이다. **거부된 호출(DeleteSnapshot 시도)도 CloudTrail에 남는다**.

한계: 1회, 1계정, 관리 이벤트만. 폴링이 20초 간격이라 값은 상한이며 사람이 콘솔에서 지울 때의 지연과 같다고 보장하지 않는다 ⚠. 복원 내용 검증과 방치 신호(CloudWatch)는 이 실행에 포함되지 않았다.
