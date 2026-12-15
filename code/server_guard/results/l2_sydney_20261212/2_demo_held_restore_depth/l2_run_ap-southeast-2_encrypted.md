# L2 실측 — 실제 AWS(테스트 계정, 최소 권한 키)에서 통합 흐름 1회

실행 2026-12-12 00:30(UTC). 정책 v03 범위 안에서만 호출했고, 키·계정 번호는 기록하지 않았다.

## 타임라인

```
[00:30:39] 수집: 자원 18개 (['role'])
[00:30:56] 준비: 볼륨 vol-0e78137e648d99062 생성(1GiB, 암호화=예, env=test, purpose=restore-check)
[00:31:49] 파이프라인 결과: vol-0e78137e648d99062 → HELD (restore_depth_insufficient)
[00:31:49] 파이프라인 소요 52초, 감사 로그 3건, 해시 체인 정상
[00:32:48] 사후 확인: 볼륨 삭제 미확인(마지막 상태 available) — 콘솔에서 vol-0e78137e648d99062를 직접 확인·삭제한다, 남은 스냅샷 ['snap-092f425db2eee8433']
[00:32:49] 거부 시험 — 스냅샷 삭제(실제 ID): 거부 ✅ (UnauthorizedOperation)
[00:32:49] 거부 시험 — 스냅샷 태그 env 변경: 거부 ✅ (UnauthorizedOperation)
[00:32:49] 거부 시험 — 태그 없는 볼륨 생성: 거부 ✅ (UnauthorizedOperation)
[00:32:49] CloudTrail 지연 측정 시작(최대 900초, 20초 간격)
[00:33:52] CloudTrail: DeleteVolume 이벤트가 호출 후 67초에 조회됨(처음 본 시각 기준 상한)
[00:33:52] CloudTrail: CreateVolume 이벤트가 호출 후 68초에 조회됨(처음 본 시각 기준 상한)
[00:33:52] CloudTrail: CreateSnapshot 이벤트가 호출 후 111초에 조회됨(처음 본 시각 기준 상한)
[00:33:52] CloudTrail: CreateVolume 이벤트가 호출 후 131초에 조회됨(처음 본 시각 기준 상한)
[00:33:52] CloudTrail: CreateVolume 이벤트가 호출 후 142초에 조회됨(처음 본 시각 기준 상한)
[00:33:52] CloudTrail: CreateVolume 이벤트가 호출 후 143초에 조회됨(처음 본 시각 기준 상한)
[00:33:52] CloudTrail: CreateVolume 이벤트가 호출 후 143초에 조회됨(처음 본 시각 기준 상한)
```

## 파이프라인 결과

| 자원 | 결과 | 사유 |
|---|---|---|
| vol-0e78137e648d99062 | **HELD** | restore_depth_insufficient |

- 소요 52초(실시간, 스냅샷 완료 대기 포함), 감사 로그 3건
- 복원 검사는 **얕은 검증**(같은 크기 볼륨을 만들 수 있는지)이다. 내용 검증은 하지 않았다
- **시험 볼륨 vol-0e78137e648d99062의 삭제를 확인하지 못했다(마지막 상태 available).** 콘솔에서 직접 확인·삭제한다(남아 있으면 비용이 날 수 있다). 스냅샷은 정책상 삭제 불가라 남았다

## 허용 밖 호출 거부

| 시도 | 결과 |
|---|---|
| 스냅샷 삭제(실제 ID) | 거부 ✅ (UnauthorizedOperation) |
| 스냅샷 태그 env 변경 | 거부 ✅ (UnauthorizedOperation) |
| 태그 없는 볼륨 생성 | 거부 ✅ (UnauthorizedOperation) |

## CloudTrail 조회 지연(사후 감지 하한)

| 이벤트 | 호출 후 처음 조회될 때까지(초, 20초 폴링 해상도) |
|---|---|
| DeleteVolume | 67 |
| CreateVolume | 68 |
| CreateSnapshot | 111 |
| CreateVolume | 131 |
| CreateVolume | 142 |
| CreateVolume | 143 |
| CreateVolume | 143 |

한계: 1회, 1계정, 관리 이벤트만. 폴링이 20초 간격이라 값은 상한이며 사람이 콘솔에서 지울 때의 지연과 같다고 보장하지 않는다 ⚠. 복원 내용 검증과 방치 신호(CloudWatch)는 이 실행에 포함되지 않았다.
