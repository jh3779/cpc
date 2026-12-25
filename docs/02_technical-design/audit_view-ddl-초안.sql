-- audit_view DDL 리뷰용 초안 (확정 아님, 운영에 실행하지 않음)
-- audit_view: 감사 원장(원본)을 검색하기 좋게 DB에 복사해 두는 표
-- 기준: PR #497(병합됨, main f10a8597)의 docs/erd/cpc-db-erd.dbml / 대상 DB: MySQL (아직 실행해 보지 않음)

CREATE TABLE audit_view (
  seq BIGINT NOT NULL,                  -- 원장의 순번을 그대로 복사
  ts TEXT,                              -- 시각
  event TEXT,                           -- 무슨 일
  request_id VARCHAR(191),              -- 요청 번호
  resource_id VARCHAR(191),             -- 어느 자원
  actor TEXT,                           -- 행위자 종류
  code TEXT,                            -- 판정·사유
  details TEXT,                         -- 상세
  prev TEXT,                            -- 앞 기록의 해시
  hash TEXT,                            -- 이 기록의 해시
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
  PRIMARY KEY (seq)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
