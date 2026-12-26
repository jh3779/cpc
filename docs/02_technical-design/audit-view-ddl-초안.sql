-- audit_view DDL 리뷰용 초안 (확정 아님, 운영에 실행하지 않음)
-- audit_view: 우리 팀(서비스 제공자)이 보는 표. 감사 원장(원본) 전체를 사건 하나당 한 줄로 복사해 검색하기 좋게 둔다.
--   기관에게 보여 줄 표는 따로 둔다(이 SQL에 없음, 결정 뒤 별도 PR).
-- 복사 대상: 원본은 schema_version이 있는 새 원장 기록뿐이다. 그 전 기록은 복사하지 않는다.
--   옛 기록에는 actor_id·actor_org_id·subject_org_id가 없고, 예약 값을 채워 넣으면 사람이 한 일이 system·all로 바뀌기 때문이다(D-136 ①).
-- 기준: PR #497(병합됨)의 docs/erd/cpc-db-erd.dbml (main f10a8597) / 대상 DB: MySQL
--   리뷰에서 MySQL 8.4(임시 컨테이너, 엄격 모드)로 이 파일이 오류 없이 실행되는 것을 확인함. 운영 대상 DB와 같은 판인지는 미확인.
-- 전제: PRIMARY KEY (seq)는 원장 순번이 서비스 전체에서 하나뿐이라는 전제다. 순번 방식은 후속 설계(D-123 ④·⑦).
-- 길이: request_id·resource_id(VARCHAR(191))는 192자부터 적재가 거부된다(엄격 모드 ERROR 1406). 원장에는 이 두 값의 길이 제한이 없어 긴 자원 ID가 남을 수 있고,
--   그런 사건은 이 표에 들어가지 못해 사본에서 빠진다. 값을 잘라 넣지는 않는다(원장과 대조가 어긋남). 이 표는 원장에서 다시 만들 수 있어야 하므로(D-123 ⑦),
--   적재 설계에서 먼저 원장에 길이 상한을 정하거나, 초과로 거부된 사건을 감사 기록에 남기는 규칙을 정해야 한다.
-- 용량: details는 MEDIUMTEXT(TEXT는 65,536바이트부터 오류, 엄격 모드를 끄면 잘려 저장됨). 경계 시험은 운영과 같은 MySQL이 필요해 이 PR에 없고, 이전 PR의 완료 조건으로 둔다(D-123 ⑩).
-- 빈 문자열: request_id·resource_id·code는 값이 없을 때 빈 문자열이므로 NOT NULL만 붙이고 빈 문자열은 막지 않는다. 사람·기관 ID와 schema_version은 CHECK로 빈 값을 막는다.

CREATE TABLE audit_view (
  seq BIGINT NOT NULL,                  -- 원장의 순번을 그대로 복사
  ts VARCHAR(64) NOT NULL,              -- 시각(원장의 isoformat 문자열, 색인을 붙일 수 있게 VARCHAR)
  event VARCHAR(64) NOT NULL,           -- 무슨 일(사건 이름은 20개, 가장 긴 것이 23자)
  request_id VARCHAR(191) NOT NULL,     -- 요청 번호(없으면 빈 문자열)
  resource_id VARCHAR(191) NOT NULL,    -- 어느 자원(없으면 빈 문자열)
  actor TEXT NOT NULL,                  -- 행위자 종류
  code TEXT NOT NULL,                   -- 판정·사유(없으면 빈 문자열)
  details MEDIUMTEXT NOT NULL,          -- 상세
  prev VARCHAR(64) NOT NULL,            -- 앞 기록의 해시(64자)
  hash VARCHAR(64) NOT NULL,            -- 이 기록의 해시(64자)
  actor_id VARCHAR(191) NOT NULL,       -- 누가 (사람이 아니면 system)
  team_id VARCHAR(191),                 -- 팀
  course_id VARCHAR(191),               -- 과정
  role_session_name TEXT,               -- 클라우드 역할 세션 이름
  actor_org_id VARCHAR(191) NOT NULL,   -- 행위자 소속 기관 (우리 팀·시스템이면 service)
  subject_org_id VARCHAR(191) NOT NULL, -- 대상 기관 (서비스 전체 작업이면 all)
  schema_version BIGINT NOT NULL,       -- 기록 형식 번호
  cloud_provider VARCHAR(191),          -- 클라우드 종류
  cloud_account_id VARCHAR(191),        -- 클라우드 계정
  region VARCHAR(191),                  -- 리전
  resource_type VARCHAR(191),           -- 자원 종류
  PRIMARY KEY (seq),
  CONSTRAINT ck_audit_view_ids CHECK (actor_id <> '' AND actor_org_id <> '' AND subject_org_id <> ''),
  CONSTRAINT ck_audit_view_schema CHECK (schema_version >= 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
