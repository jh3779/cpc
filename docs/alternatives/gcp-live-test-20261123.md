# GCP 실행 시험 기록 — 삭제 게이트를 실제 GCP에서 돌려 본 결과와 AWS·GCP 기본 안전장치 비교

작성 2026-11-23(월) · 시험 2026-11-23(월) · **상태: 기록(팀 합의 전)** · 표기: ✅ 확인 / ⚠️ 2차(문서·검색) / 🟡 가정 / ⬜ 미확인
관련: [기획서](../../PLAN.md) · [인터뷰 기록 6절](interview-security-ops-20261121.md) · [기성 도구 매트릭스](existing-tools-capability-matrix-20261119.md) · [정책 v03](iam-policy-v03.json) · [타당성 종합](../validity/00-validity-assessment-20261120.md)

## 0. 한눈에
- 사용자 요청("구글 클라우드를 쓴다면?")으로 **삭제 게이트를 실제 GCP에서 돌려 보았다.** 이 프로젝트의 주장 범위는 여전히 AWS 한정이고, 이 기록은 **확장 가능성의 근거**이지 "GCP 지원"이 아니다.
- **게이트·실행기·백업 검증기·모델·포트·탐지기를 한 줄도 고치지 않고** 새 GCP 어댑터만 붙여 돌았다(변경 파일은 어댑터·시험·안내 파일뿐) ✅.
- 디스크·스냅샷 시험 5건 통과, 서비스 계정 시험 5건 통과·1건 `xfail`(설계대로). 서비스 계정 시험은 첫 실행에서 1건 실패했고 원인은 IAM 목록의 **반영 지연**이었다(4절).
- **공유 역할 빈칸(T-5)이 GCP에서도 재현**됐고, 이번에는 삭제가 **실제로 실행**됐다(AWS는 정책 v03이 `iam:Delete*`를 거부해 실제 삭제가 불가능했고 모의로만 재현). 결과는 4절 표.
- **GCP에서는 "함수 삭제 뒤 남은 로그 그룹" 장면이 성립하지 않는다**(서비스별 로그 버킷이 없음) ✅. 반대로 서비스 계정 사용처는 조회할 수 있다 ✅.
- 시험은 전용 임시 프로젝트 2개에서만 했고 둘 다 **삭제를 요청**했다. 기존 프로젝트는 건드리지 않았다.

## 1. 환경과 안전장치
- 코드: 학습 저장소 `server_guard` 커밋 `6c1ddbf`를 **읽기 전용**으로 열었다. 시험은 이 저장소의 **로컬 시험 브랜치**(커밋 `853c6d8`·`09360ce`, 가상 AWS 시험은 `20073f4`)에 복사본을 두고 돌렸으며 **코드는 이 저장소에 올리지 않았다**(로컬 전용, 결과만 기록).
- 시험 전용 gcloud 설정을 따로 만들었고(시험 후 삭제), 파이썬 가상환경은 임시 폴더에 새로 만들었다. 기본 gcloud 설정과 기존 conda 환경은 바꾸지 않았다.
- **격리 장치**: 인증은 사용자 계정(ADC)이라 다른 프로젝트에도 권한이 있었다. 어댑터는 프로젝트 ID가 허용 접두어(`sg-gcp-test-`)로 시작하고 환경변수와 같을 때만 생성되며, 다른 프로젝트 ID는 네트워크 호출 전에 거부한다(시험으로 확인 ✅).
- 시험 프로젝트 ID·계정·결제 계정 번호는 코드와 이 문서에 쓰지 않았다.

## 2. 어댑터 규모
- GCP 어댑터 **274줄**(디스크·스냅샷·인스턴스·서비스 계정, 얕은 복원 검사, 사용처 조회), 시험 217줄(디스크·스냅샷 127 + 서비스 계정 90). AWS 어댑터는 261줄이었다.
- GCP 서비스 계정에는 **라벨이 없어 설명(description)에 `sg:env=test;created-for=…` 형태로 태그를 실었다**(어댑터 방식. 서비스 계정은 라벨 대신 별도 '태그'(리소스 매니저 태그 바인딩)를 쓴다고 문서에 안내되며 라벨 지원 문서는 찾지 못했다 ⚠️). IAM v1에는 서비스 계정 생성 시각이 없어 조회 시각으로 채웠다.
- **판정 로직이 전부 클라우드 중립은 아니다**: 잔존 로그 그룹 탐지는 `/aws/lambda/` 접두어를 고정해 둔다(`detectors.py:39`, 학습 저장소 `6c1ddbf`). 이번 시험은 이 분기를 쓰지 않았다(GCP에 해당 장면이 없어서).

## 3. 시험 1 — 디스크·스냅샷 (실제 GCP, 서울 `asia-northeast3-a`, 10GB 표준 디스크)
| 시험 | 입력 | 기대 | 결과 |
|---|---|---|---|
| 격리 장치 | 허용 접두어가 아닌 프로젝트 ID, 환경변수 불일치 | 생성자 거부 | 통과 ✅ |
| T-1 백업 없는 삭제 | 스냅샷 없는 디스크, 유효한 승인 | 거부 `no_backup`, 디스크 유지 | 통과 ✅ (10초) |
| 성공 경로 | 스냅샷 READY → 복원 검사 → 승인 → 삭제 | 허용 → 삭제 실행 → 디스크 조회 불가, 스냅샷은 남음 | 통과 ✅ (94초) |
| T-2 오래된 백업 | 백업 기준 1초(시험용 값) | 보류 `backup_stale` | 통과 ✅ (79초) |
| 범위 밖 | 라벨 `env=keep` 디스크(백업 있음) | 거부 `out_of_scope`, 디스크 유지 | 통과 ✅ (79초) |

전체 5건 통과, 287초. 복원 검사는 **얕은 검증**(스냅샷 READY와 같은 크기 디스크 생성 성공)이라 AWS 실제 시험과 같은 수준이다. 시험이 만든 디스크·스냅샷은 종료 때 모두 지웠다(삭제 후 남은 디스크·스냅샷 0개 ✅).

## 4. 시험 2 — 서비스 계정(T-4·T-5의 GCP 대응)
무대: Cloud Run 서비스 `svc-a`·`svc-b`가 서비스 계정 `sg-role-shared`를 같이 쓰고 `svc-a`만 삭제. 서비스 계정 `sg-role-orphan`(`created-for`가 사라진 서비스, 쓰는 서비스 없음)과 `sg-role-plain`(`created-for` 없음)을 더했다.

| 시험 | 기대 | 결과 |
|---|---|---|
| T-4 대조 | 쓰는 서비스가 없고 `created-for` 서비스가 사라진 서비스 계정을 잔존으로 탐지 | 통과 ✅ (탐지기의 역할 분기가 GCP에서도 그대로 동작) |
| T-4 빈칸 | `created-for` 표시가 없으면 못 찾음 | 통과 ✅ (AWS와 같은 약점) |
| T-5 허용 | `svc-b`가 쓰는 계정이 잔존 후보로 올라오고 게이트가 ALLOW. 사용처 조회는 `["svc-b"]` | 통과 ✅ |
| T-5 기대 | 사용 중인 계정은 ALLOW가 아니어야 함 | **현재 실패**(`xfail`, 미해결) |
| T-5 실행 | 승인 후 삭제 실행, 계정이 목록에서 사라짐 | 통과 ✅ |

**첫 실행에서 1건 실패**했다. 삭제가 `EXECUTED`로 끝난 직후 서비스 계정이 목록에 아직 보였다. 직후 `gcloud`로 목록과 조회를 확인하니 삭제가 이뤄져 있었고(목록에서 사라짐, 조회 `PERMISSION_DENIED`), **IAM 목록의 반영 지연**이었다. 지연 대기(최대 60초)를 넣어 복구한 환경에서 처음부터 재실행해 5건 통과·1건 `xfail`, 지연 **1초**를 쟀다. 이 한 번의 실행으로 지연 시간의 분포는 알 수 없다 ⬜.

**삭제된 서비스 계정을 쓰던 `svc-b`에 생긴 일** (시험 밖에서 관찰, 모두 ✅)
| 관찰 | 결과 |
|---|---|
| 설정 | 삭제된 서비스 계정을 계속 가리킴 |
| 기존 리비전 | `Ready` 유지, 인증 호출 HTTP 200 (이미 떠 있던 인스턴스; 새 인스턴스가 필요한 시점의 동작은 확인 못 함 ⬜) |
| 새 리비전 만들기 | **실패**: `iam.serviceaccounts.actAs` 거부(계정이 없을 수 있음) |
| 계정 복구(`undelete`) | 감사 로그(`DeleteServiceAccount`)에서 고유 ID를 찾아 복구 성공, **설명에 담은 태그까지 보존** |
| 복구 후 새 리비전 | 정상 배포 |

즉 **삭제의 피해가 즉시 서비스 중단이 아니라 "다음 배포가 막히는 지연된 고장"으로 나타났고**, 고유 ID만 알면 복구할 수 있었다. 고유 ID를 삭제 전에 기록해 두지 않으면 감사 로그에서 찾아야 한다는 점이 운영상 포인트다.

## 5. 수동 확인 (gcloud·REST, 임시 프로젝트 안에서)
| 항목 | 확인 결과 |
|---|---|
| 스냅샷 휴지통 | 시험에서 지운 스냅샷 3개가 `recoverableSnapshots`에 들어감, 보관 만료까지 **72시간**(기본 3일). 이 API는 **beta 경로만 응답**(v1은 404) ✅ |
| 디스크 휴지통 | `recoverableDisks`가 구역·전역 두 경로 모두 **404**(존재하지 않음) ✅. 삭제한 디스크는 조회되지 않음 ✅ |
| 서비스 계정 삭제·복구 | 삭제 직후 조회 불가 → `undelete` 즉시 성공 ✅ (30일 보관은 문서 기준 ⚠️) |
| 로그 버킷 | 사용자 정의 버킷 삭제 직후 `DELETE_REQUESTED`, `undelete` 후 `ACTIVE` ✅ (7일 대기는 문서 기준 ⚠️) |
| 서비스별 로그 버킷 | 서비스를 배포하고 `svc-a`를 지운 뒤에도 프로젝트의 로그 버킷은 **기본 2개**(보관 30일·400일)뿐 ✅ |

## 6. 이 결과가 말하는 것 / 말하지 않는 것
**말하는 것**
1. 삭제 게이트의 판정 구조(승인 바인딩·범위·백업 검증·실패-폐쇄)는 `CloudPort` 뒤 어댑터만 바꿔 **다른 클라우드에서도 같은 판정**을 냈다.
2. T-5 빈칸은 클라우드가 달라도 같은 모양으로 남는다. GCP에서는 **사용처 신호를 조회할 수 있어**(Cloud Run 서비스의 실행 계정) PLAN의 설계 후보 ①-A를 "표시" 이상으로 구현할 근거가 있다(조회 수준 ✅, 게이트 수정·시험은 안 함).
3. 클라우드마다 **기본 안전장치가 다르다**(7절). 같은 3층 구조여도 어느 층이 더 필요한지가 달라진다 🟡.

**말하지 않는 것**
- "GCP도 지원한다", "다른 클라우드에서 동작한다"(시험은 Compute Engine 디스크·스냅샷과 서비스 계정·Cloud Run 사용처 조회, 각각 1회, 서울 리전뿐).
- 최소 권한 정책과 IAM 거부 시험: 인증이 사용자 계정(권한 넓음)이라 **정책이 막아 주는 경로는 시험하지 못했다** ⬜.
- 복원 내용 검증과 손상 백업(T-3), 인스턴스 경로, 로그 그룹 탐지의 GCP 적용 ⬜.
- 비용: 청구액을 확인하지 못했다. 10GB 표준 디스크·스냅샷·유휴 Cloud Run 서비스를 몇 분 쓴 소액으로 **1달러 미만으로 추정**한다 ⚠️.

## 7. AWS와 GCP의 기본 안전장치 비교
| 우리가 다루는 것 | AWS(현재 기획) | GCP | 확인 |
|---|---|---|---|
| 유휴 탐지·중지 | Compute Optimizer, Instance Scheduler 등 | Recommender의 유휴 VM(1~14일)·유휴 디스크(15일 미연결) 권고. 데이터가 있는 디스크의 삭제 권고에는 스냅샷 단계가 포함 | ⚠️ |
| 삭제 취소 | EBS Recycle Bin(규칙이 있을 때, 볼륨 1~7일·스냅샷 1~365일) | **스냅샷만** 휴지통(기본 3일, 조직 정책 0~7일, beta). **디스크는 휴지통 없음** | ✅ 5절 |
| 공유 역할·서비스 계정 삭제 | 정책 v03이 `iam:Delete*`를 명시 거부해 운영 도달이 막힘(가상 AWS에서만 재현) | 삭제 가능, `undelete` 복구(문서상 30일), 같은 이름으로 새로 만들면 별개 ID | ✅ 4·5절 |
| 사용처 확인 신호 | Lambda 함수 목록 등(정책 v03에 읽기 권한 있음) | Cloud Run 서비스의 실행 계정으로 조회. Activity Analyzer·서비스 계정 인사이트(90일 미사용)도 제공하되 Google API 밖 인증은 추적 안 됨 | ✅ 조회, ⚠️ 나머지 |
| 함수 삭제 뒤 남는 로그 | **함수별 로그 그룹**이 남음(우리 ⓑ의 근거 중 하나) | 서비스별 로그 버킷이 **없음**. 사용자 정의 버킷은 삭제 후 7일 대기 | ✅ 5절 |
| 일괄 정리 도구 | cloud-nuke, Cloud Custodian | gcp-nuke(커뮤니티, beta), cloud-nuke의 GCP 패키지 | ⚠️ |

해석 🟡: GCP는 디스크 복구 장치가 약해 "복원 검증된 스냅샷이 있어야 삭제"(ⓐ)의 몫이 **커질** 수 있고, 서비스 계정 복구·로그 대기·내장 사용처 신호 때문에 잔존물 묶음(ⓑ)의 몫은 **줄어들** 수 있다. 실측은 아니다.

## 8. 한계와 미확인 ⬜
- 스냅샷 휴지통 복구는 beta API(`recoverableSnapshots.recover`)로 존재함을 공개 API 설명서에서 확인했으나(✅) **정식 출시 여부와 실제 복구 동작은 확인하지 못했다** ⬜. GCP용 가상 서버는 오픈소스가 있다(Vera GCP 등 ⚠️, 성숙도·호환성 미확인). 이들은 [미시험 항목과 실험 준비](untested-experiments-20261123.md)의 G-2·G-8에서 다룬다.
- 새 인스턴스가 필요한 시점(콜드 스타트)에 삭제된 서비스 계정이 서비스에 주는 영향.
- IAM 목록 반영 지연의 분포(1회 측정 1초, 첫 실행은 즉시 조회에서 이전 상태).
- 프로젝트 삭제: 두 임시 프로젝트 모두 `describe` 기준 삭제 요청 상태이고 결제 연결이 해제됐다. 목록 조회에는 삭제 요청 후에도 ACTIVE로 한동안 보였다(반영 지연). 영구 삭제는 문서상 30일 뒤 ⚠️. 청구액은 결제 콘솔에서 확인이 필요하다.

## 9. 후속 (미결정, 팀 결정)
- 이 기록을 PLAN의 "확장은 향후 과제" 근거로 연결할지(PLAN 수정은 별도 PR).
- 게이트에 사용처 확인(①-A)을 넣을 때 GCP 쪽 신호를 쓸지.
- GCP 실측을 더 넓힐지(최소 권한 서비스 계정, 인스턴스, 로그 버킷). 12-01(화) 동결 전에는 권하지 않는다.

## 10. 출처 (⚠️ 공식 문서·검색 결과, 2026-11-23(월) 조회)
- [Idle resources recommendations](https://docs.cloud.google.com/compute/docs/viewing-and-applying-idle-resources-recommendations) · [Idle persistent disk recommendations](https://docs.cloud.google.com/compute/docs/disks/viewing-and-applying-idle-pd-recommendations)
- [Delete and undelete service accounts](https://docs.cloud.google.com/iam/docs/service-accounts-delete-undelete) · [Tools to understand service account usage](https://docs.cloud.google.com/iam/docs/service-account-usage-tools)
- [Manage snapshots in the recycle bin](https://docs.cloud.google.com/compute/docs/disks/manage-recycle-bin) · [Configure the recycle bin retention policy](https://docs.cloud.google.com/compute/docs/disks/configure-recycle-bin) · [Method: disks.delete](https://docs.cloud.google.com/compute/docs/reference/rest/v1/disks/delete)
- [Logging buckets undelete](https://docs.cloud.google.com/logging/docs/reference/v2/rest/v2/organizations.locations.buckets/undelete) · [Tags for service accounts](https://cloud.google.com/iam/docs/service-accounts-tags) · [Vera GCP(Compute 가상 서버)](https://project-vera.github.io/vera-gcp)
- [cloud-nuke GCP package](https://pkg.go.dev/github.com/gruntwork-io/cloud-nuke@v0.43.0/gcp) · [gcp-nuke](https://libraries.io/go/github.com%2Fekristen%2Fgcp-nuke)
