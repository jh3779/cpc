-- CPC 공용 DB DDL (MySQL 8.4) — 초안, 운영에 실행하지 않음
-- 기준: docs/erd/cpc-db-erd.dbml (표 45개·외래 키 70개, D-144·D-145(팀 합의 미확인)·D-154). 빈 DB에 한 번 실행한다.
-- 「소유자 리뷰 전」 표는 D-131 ⑥에 따라 확정하지 않았다. guard_* 4개는 지금 코드의 정의 그대로다.
-- 시각은 UTC ISO 8601 글자다. 금액은 DECIMAL(18,8)이다.

CREATE TABLE institutions (
  institution_id VARCHAR(191) NOT NULL PRIMARY KEY,
  name VARCHAR(191),
  mode VARCHAR(191),
  tag_prefix VARCHAR(191),
  verify_status VARCHAR(191),
  default_retention_days BIGINT,
  member_cap BIGINT,
  course_cap BIGINT NOT NULL DEFAULT 1,
  notice_pct BIGINT,
  warn_pct BIGINT,
  block_pct BIGINT,
  stop_pct BIGINT,
  auto_stop_enabled BIGINT,
  created_at VARCHAR(40),
  CONSTRAINT ck_institutions_auto_stop CHECK (auto_stop_enabled IN (0, 1)),
  CONSTRAINT ck_institutions_course_cap CHECK (course_cap >= 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE courses (
  course_id VARCHAR(191) NOT NULL PRIMARY KEY,
  institution_id VARCHAR(191) NOT NULL,
  name VARCHAR(191),
  course_tag VARCHAR(191),
  starts_on VARCHAR(40),
  ends_on VARCHAR(40),
  budget_limit_usd DECIMAL(18,8),
  member_cap BIGINT NOT NULL DEFAULT 30,
  student_cap BIGINT,
  settings_version VARCHAR(191),
  CONSTRAINT fk_courses_institution_id FOREIGN KEY (institution_id) REFERENCES institutions (institution_id),
  CONSTRAINT ck_courses_member_cap CHECK (member_cap >= 30),
  CONSTRAINT ck_courses_student_cap CHECK (student_cap >= 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE cloud_accounts (
  cloud_account_id VARCHAR(64) NOT NULL PRIMARY KEY,
  institution_id VARCHAR(191) NOT NULL,
  course_id VARCHAR(191),
  provider VARCHAR(191),
  account_ref VARCHAR(191),
  external_id VARCHAR(191),
  read_role_ref VARCHAR(191),
  delete_role_ref VARCHAR(191),
  tag_role_ref VARCHAR(191),
  template_version VARCHAR(191),
  checked_at VARCHAR(40),
  check_result VARCHAR(191),
  connection_version BIGINT NOT NULL,
  region VARCHAR(191),
  disconnected_at VARCHAR(40),
  CONSTRAINT uq_cloud_accounts_external_id UNIQUE (external_id),
  CONSTRAINT uq_cloud_accounts_1 UNIQUE (provider, account_ref),
  CONSTRAINT fk_cloud_accounts_institution_id FOREIGN KEY (institution_id) REFERENCES institutions (institution_id),
  CONSTRAINT fk_cloud_accounts_course_id FOREIGN KEY (course_id) REFERENCES courses (course_id),
  CONSTRAINT ck_cloud_accounts_external_id CHECK (provider <> 'aws' OR (external_id IS NOT NULL AND external_id <> ''))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE teams (
  team_id VARCHAR(191) NOT NULL PRIMARY KEY,
  institution_id VARCHAR(191) NOT NULL,
  course_id VARCHAR(191),
  name VARCHAR(191),
  admin_enrollment_id VARCHAR(191),
  admin_generation BIGINT NOT NULL,
  approver_channel_id VARCHAR(191),
  team_channel_id VARCHAR(191),
  approver_set_version BIGINT NOT NULL,
  CONSTRAINT uq_teams_admin_enrollment_id UNIQUE (admin_enrollment_id),
  CONSTRAINT fk_teams_institution_id FOREIGN KEY (institution_id) REFERENCES institutions (institution_id),
  CONSTRAINT fk_teams_course_id FOREIGN KEY (course_id) REFERENCES courses (course_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE users (
  github_id BIGINT NOT NULL PRIMARY KEY,
  login VARCHAR(191),
  first_seen VARCHAR(40),
  last_seen VARCHAR(40),
  revoke_epoch BIGINT NOT NULL,
  link_version BIGINT NOT NULL,
  first_link_version BIGINT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE members (
  member_id VARCHAR(191) NOT NULL PRIMARY KEY,
  institution_id VARCHAR(191) NOT NULL,
  github_id BIGINT,
  role VARCHAR(191),
  status VARCHAR(191),
  joined_at VARCHAR(40),
  membership_version BIGINT NOT NULL,
  CONSTRAINT uq_members_1 UNIQUE (institution_id, github_id),
  CONSTRAINT fk_members_institution_id FOREIGN KEY (institution_id) REFERENCES institutions (institution_id),
  CONSTRAINT fk_members_github_id FOREIGN KEY (github_id) REFERENCES users (github_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE enrollments (
  enrollment_id VARCHAR(191) NOT NULL PRIMARY KEY,
  member_id VARCHAR(191) NOT NULL,
  team_id VARCHAR(191) NOT NULL,
  team_role VARCHAR(191),
  enrolled_at VARCHAR(40),
  left_at VARCHAR(40),
  active_member_id VARCHAR(191),
  link_notice_confirmed_at VARCHAR(40),
  link_notice_version BIGINT,
  CONSTRAINT uq_enrollments_active_member_id UNIQUE (active_member_id),
  CONSTRAINT fk_enrollments_member_id FOREIGN KEY (member_id) REFERENCES members (member_id),
  CONSTRAINT fk_enrollments_team_id FOREIGN KEY (team_id) REFERENCES teams (team_id),
  CONSTRAINT ck_enrollments_active CHECK (active_member_id IS NULL OR active_member_id = member_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE invites (
  invite_id VARCHAR(191) NOT NULL PRIMARY KEY,
  institution_id VARCHAR(191) NOT NULL,
  course_id VARCHAR(191),
  team_id VARCHAR(191),
  grant_role VARCHAR(191),
  token_hash VARCHAR(191) NOT NULL,
  created_by VARCHAR(191) NOT NULL,
  expires_at VARCHAR(40) NOT NULL,
  used_at VARCHAR(40),
  used_by_github_id BIGINT,
  cancelled_at VARCHAR(40),
  CONSTRAINT uq_invites_token_hash UNIQUE (token_hash),
  CONSTRAINT uq_invites_course UNIQUE (invite_id, course_id),
  CONSTRAINT fk_invites_institution_id FOREIGN KEY (institution_id) REFERENCES institutions (institution_id),
  CONSTRAINT fk_invites_course_id FOREIGN KEY (course_id) REFERENCES courses (course_id),
  CONSTRAINT fk_invites_team_id FOREIGN KEY (team_id) REFERENCES teams (team_id),
  CONSTRAINT fk_invites_created_by FOREIGN KEY (created_by) REFERENCES members (member_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE course_roster (
  roster_entry_id VARCHAR(191) NOT NULL PRIMARY KEY,
  course_id VARCHAR(191) NOT NULL,
  name VARCHAR(191),
  name_key VARCHAR(191),
  created_at VARCHAR(40) NOT NULL,
  closed_at VARCHAR(40),
  CONSTRAINT uq_course_roster_name_key UNIQUE (course_id, name_key),
  CONSTRAINT uq_course_roster_course UNIQUE (roster_entry_id, course_id),
  CONSTRAINT fk_course_roster_course_id FOREIGN KEY (course_id) REFERENCES courses (course_id),
  CONSTRAINT ck_course_roster_name CHECK ((name IS NULL) = (name_key IS NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE course_memberships (
  course_membership_id VARCHAR(191) NOT NULL PRIMARY KEY,
  course_id VARCHAR(191) NOT NULL,
  member_id VARCHAR(191) NOT NULL,
  roster_entry_id VARCHAR(191) NOT NULL,
  invite_id VARCHAR(191) NOT NULL,
  joined_at VARCHAR(40) NOT NULL,
  left_at VARCHAR(40),
  readmitted_at VARCHAR(40),
  is_active BIGINT,
  CONSTRAINT uq_course_memberships_roster UNIQUE (roster_entry_id, is_active),
  CONSTRAINT uq_course_memberships_member UNIQUE (course_id, member_id, is_active),
  CONSTRAINT fk_course_memberships_member_id FOREIGN KEY (member_id) REFERENCES members (member_id),
  CONSTRAINT fk_course_memberships_roster FOREIGN KEY (roster_entry_id, course_id) REFERENCES course_roster (roster_entry_id, course_id),
  CONSTRAINT fk_course_memberships_invite FOREIGN KEY (invite_id, course_id) REFERENCES invites (invite_id, course_id),
  CONSTRAINT ck_course_memberships_active CHECK (is_active = 1),
  CONSTRAINT ck_course_memberships_left CHECK ((left_at IS NULL) = (is_active IS NOT NULL)),
  CONSTRAINT ck_course_memberships_readmitted CHECK (readmitted_at IS NULL OR left_at IS NOT NULL)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE course_join_attempts (
  course_join_attempt_id VARCHAR(191) NOT NULL PRIMARY KEY,
  course_id VARCHAR(191) NOT NULL,
  github_id BIGINT NOT NULL,
  login VARCHAR(191),
  failed_count BIGINT NOT NULL,
  last_failed_at VARCHAR(40),
  blocked_at VARCHAR(40),
  CONSTRAINT uq_course_join_attempts_person UNIQUE (course_id, github_id),
  CONSTRAINT fk_course_join_attempts_course_id FOREIGN KEY (course_id) REFERENCES courses (course_id),
  CONSTRAINT ck_course_join_attempts_count CHECK (failed_count >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE consents (
  consent_id VARCHAR(191) NOT NULL PRIMARY KEY,
  member_id VARCHAR(191) NOT NULL,
  course_id VARCHAR(191) NOT NULL,
  kind VARCHAR(191),
  text_version VARCHAR(191),
  agreed_at VARCHAR(40),
  withdrawn_at VARCHAR(40),
  CONSTRAINT fk_consents_member_id FOREIGN KEY (member_id) REFERENCES members (member_id),
  CONSTRAINT fk_consents_course_id FOREIGN KEY (course_id) REFERENCES courses (course_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE usage_records (
  usage_id VARCHAR(191) NOT NULL PRIMARY KEY,
  member_id VARCHAR(191),
  team_id VARCHAR(191),
  cloud_account_id VARCHAR(64),
  plan_id VARCHAR(255),
  resource_id VARCHAR(512),
  resource_kind VARCHAR(32),
  started_at VARCHAR(40),
  ended_at VARCHAR(40),
  size_gb DOUBLE,
  region VARCHAR(191),
  location VARCHAR(64),
  spec VARCHAR(191),
  event_source VARCHAR(191),
  collected_at VARCHAR(40),
  state VARCHAR(191),
  CONSTRAINT fk_usage_records_member_id FOREIGN KEY (member_id) REFERENCES members (member_id),
  CONSTRAINT fk_usage_records_team_id FOREIGN KEY (team_id) REFERENCES teams (team_id),
  CONSTRAINT fk_usage_records_cloud_account_id FOREIGN KEY (cloud_account_id) REFERENCES cloud_accounts (cloud_account_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE usage_events (
  usage_event_id VARCHAR(191) NOT NULL PRIMARY KEY,
  cloud_account_id VARCHAR(64) NOT NULL,
  location VARCHAR(64) NOT NULL,
  resource_id VARCHAR(512) NOT NULL,
  resource_kind VARCHAR(32) NOT NULL,
  event_type VARCHAR(32) NOT NULL,
  occurred_at VARCHAR(40) NOT NULL,
  collected_at VARCHAR(40),
  event_source VARCHAR(191),
  details MEDIUMTEXT,
  CONSTRAINT uq_usage_events_1 UNIQUE (cloud_account_id, location, resource_kind, resource_id, event_type, occurred_at),
  CONSTRAINT fk_usage_events_cloud_account_id FOREIGN KEY (cloud_account_id) REFERENCES cloud_accounts (cloud_account_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE unread_kinds (
  cloud_account_id VARCHAR(64) NOT NULL,
  location VARCHAR(64) NOT NULL,
  resource_kind VARCHAR(32) NOT NULL,
  unread_since VARCHAR(40) NOT NULL,
  PRIMARY KEY (cloud_account_id, location, resource_kind),
  CONSTRAINT fk_unread_kinds_cloud_account_id FOREIGN KEY (cloud_account_id) REFERENCES cloud_accounts (cloud_account_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE llm_usage_records (
  llm_usage_id VARCHAR(191) NOT NULL PRIMARY KEY,
  request_id VARCHAR(191) NOT NULL,
  github_id BIGINT,
  member_id VARCHAR(191),
  team_id VARCHAR(191),
  model VARCHAR(191),
  input_tokens BIGINT,
  output_tokens BIGINT,
  cost_usd DECIMAL(18,8),
  pricing_version VARCHAR(191),
  reserved_cost_usd DECIMAL(18,8) NOT NULL,
  adjusted_cost_usd DECIMAL(18,8),
  state VARCHAR(191) NOT NULL,
  slot_released_at VARCHAR(40),
  called_at VARCHAR(40) NOT NULL,
  CONSTRAINT uq_llm_usage_records_request_id UNIQUE (request_id),
  CONSTRAINT fk_llm_usage_records_github_id FOREIGN KEY (github_id) REFERENCES users (github_id),
  CONSTRAINT fk_llm_usage_records_member_id FOREIGN KEY (member_id) REFERENCES members (member_id),
  CONSTRAINT fk_llm_usage_records_team_id FOREIGN KEY (team_id) REFERENCES teams (team_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE audit_view (
  seq BIGINT NOT NULL,                  -- 원장의 순번을 그대로 복사
  ts VARCHAR(64) NOT NULL,              -- 시각(원장의 isoformat 문자열, 색인을 붙일 수 있게 VARCHAR)
  event VARCHAR(64) NOT NULL,           -- 무슨 일(사건 이름은 20개, 가장 긴 것이 23자)
  request_id TEXT NOT NULL,             -- 요청 번호(없으면 빈 문자열)
  resource_id TEXT NOT NULL,            -- 어느 자원(없으면 빈 문자열)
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

CREATE TABLE oauth_states (
  state_hash VARCHAR(191) NOT NULL PRIMARY KEY,
  expires_at VARCHAR(40)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE sessions (
  token_hash VARCHAR(191) NOT NULL PRIMARY KEY,
  github_id BIGINT NOT NULL,
  expires_at VARCHAR(40) NOT NULL,
  member_id VARCHAR(191),
  issued_at VARCHAR(40) NOT NULL,
  last_seen_at VARCHAR(40),
  revoke_epoch BIGINT,
  CONSTRAINT fk_sessions_github_id FOREIGN KEY (github_id) REFERENCES users (github_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE plan_owners (
  plan_id VARCHAR(255) NOT NULL PRIMARY KEY,
  github_id BIGINT,
  created_at VARCHAR(40),
  member_id VARCHAR(191),
  team_id VARCHAR(191),
  cloud_account_id VARCHAR(64),
  is_migrated BIGINT NOT NULL,
  CONSTRAINT fk_plan_owners_github_id FOREIGN KEY (github_id) REFERENCES users (github_id),
  CONSTRAINT fk_plan_owners_member_id FOREIGN KEY (member_id) REFERENCES members (member_id),
  CONSTRAINT fk_plan_owners_cloud_account_id FOREIGN KEY (cloud_account_id) REFERENCES cloud_accounts (cloud_account_id),
  CONSTRAINT fk_plan_owners_team_id FOREIGN KEY (team_id) REFERENCES teams (team_id),
  CONSTRAINT ck_plan_owners_migrated CHECK (is_migrated IN (0, 1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE resources (
  resource_no BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  cloud_account_id VARCHAR(64) NOT NULL,
  location VARCHAR(64) NOT NULL,
  resource_type VARCHAR(32) NOT NULL,
  resource_id VARCHAR(512) NOT NULL,
  plan_id VARCHAR(255),
  responsible_github_id BIGINT,
  responsibility_seq BIGINT,
  assigned_at VARCHAR(40),
  response_gen BIGINT NOT NULL,
  first_seen_at VARCHAR(40),
  ask_again_at VARCHAR(40),
  expires_at VARCHAR(40),
  kept_at VARCHAR(40),
  CONSTRAINT uq_resources_1 UNIQUE (cloud_account_id, location, resource_type, resource_id),
  CONSTRAINT fk_resources_plan_id FOREIGN KEY (plan_id) REFERENCES plan_owners (plan_id),
  CONSTRAINT fk_resources_cloud_account_id FOREIGN KEY (cloud_account_id) REFERENCES cloud_accounts (cloud_account_id),
  CONSTRAINT fk_resources_responsible_github_id FOREIGN KEY (responsible_github_id) REFERENCES users (github_id),
  CONSTRAINT ck_resources_kept CHECK (kept_at IS NULL OR expires_at IS NULL)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE history (
  id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  at VARCHAR(191),
  kind VARCHAR(191),
  mode VARCHAR(191),
  project TEXT,
  plan_id VARCHAR(255),
  status VARCHAR(191),
  detail MEDIUMTEXT,
  github_id BIGINT,
  CONSTRAINT fk_history_github_id FOREIGN KEY (github_id) REFERENCES users (github_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE account_links (
  discord_user_id VARCHAR(191) NOT NULL PRIMARY KEY,
  verify_method VARCHAR(191),
  verified_at VARCHAR(40),
  github_id BIGINT NOT NULL,
  CONSTRAINT fk_account_links_github_id FOREIGN KEY (github_id) REFERENCES users (github_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE link_attempts (
  link_attempt_id VARCHAR(191) NOT NULL PRIMARY KEY,
  github_id BIGINT NOT NULL,
  kind VARCHAR(191),
  discord_user_id VARCHAR(191),
  expires_at VARCHAR(40),
  status VARCHAR(191),
  confirmed_at VARCHAR(40),
  active_github_id BIGINT,
  old_discord_user_id VARCHAR(191),
  old_confirmed_at VARCHAR(40),
  new_confirmed_at VARCHAR(40),
  session_hash VARCHAR(191),
  state_hash VARCHAR(191),
  CONSTRAINT uq_link_attempts_active_github_id UNIQUE (active_github_id),
  CONSTRAINT fk_link_attempts_github_id FOREIGN KEY (github_id) REFERENCES users (github_id),
  CONSTRAINT ck_link_attempts_active CHECK (active_github_id IS NULL OR active_github_id = github_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE cleanup_requests (
  request_id VARCHAR(191) NOT NULL PRIMARY KEY,
  plan_id VARCHAR(255) NOT NULL,
  requester_github_id BIGINT NOT NULL,
  policy_version VARCHAR(191) NOT NULL,
  state VARCHAR(191) NOT NULL,
  version BIGINT NOT NULL,
  requested_at VARCHAR(40) NOT NULL,
  expires_at VARCHAR(40),
  CONSTRAINT fk_cleanup_requests_plan_id FOREIGN KEY (plan_id) REFERENCES plan_owners (plan_id),
  CONSTRAINT fk_cleanup_requests_requester_github_id FOREIGN KEY (requester_github_id) REFERENCES users (github_id),
  CONSTRAINT ck_cleanup_requests_state CHECK (state IN ('active', 'closing', 'closed'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE cleanup_request_resources (
  request_id VARCHAR(191) NOT NULL,
  resource_no BIGINT NOT NULL,
  active_resource_no BIGINT,
  PRIMARY KEY (request_id, resource_no),
  CONSTRAINT uq_cleanup_request_resources_active_resource_no UNIQUE (active_resource_no),
  CONSTRAINT fk_cleanup_request_resources_request_id FOREIGN KEY (request_id) REFERENCES cleanup_requests (request_id),
  CONSTRAINT fk_cleanup_request_resources_resource_no FOREIGN KEY (resource_no) REFERENCES resources (resource_no),
  CONSTRAINT ck_cleanup_request_resources_active CHECK (active_resource_no IS NULL OR active_resource_no = resource_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE bot_deliveries (
  alert_id VARCHAR(255) NOT NULL PRIMARY KEY,
  alert_key VARCHAR(512) NOT NULL,
  team_id VARCHAR(191),
  resource_no BIGINT,
  resource_kind VARCHAR(32),
  creator_seq BIGINT,
  state VARCHAR(191) NOT NULL,
  kind VARCHAR(191) NOT NULL,
  expires_on VARCHAR(40),
  channel_id VARCHAR(191),
  message_id VARCHAR(191),
  discord_user_id VARCHAR(191),
  link_version BIGINT,
  response_gen BIGINT,
  approver_set_version BIGINT,
  claim_owner VARCHAR(191),
  claimed_at VARCHAR(40),
  first_claimed_at VARCHAR(40),
  available_at VARCHAR(40),
  sent_at VARCHAR(40),
  response_code BIGINT,
  verified_at VARCHAR(40),
  check_started_at VARCHAR(40),
  escalated_at VARCHAR(40),
  CONSTRAINT uq_bot_deliveries_alert_key UNIQUE (alert_key),
  CONSTRAINT fk_bot_deliveries_team_id FOREIGN KEY (team_id) REFERENCES teams (team_id),
  CONSTRAINT fk_bot_deliveries_resource_no FOREIGN KEY (resource_no) REFERENCES resources (resource_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE bot_buttons (
  token VARCHAR(191) NOT NULL PRIMARY KEY,
  request_id VARCHAR(191),
  request_version BIGINT,
  alert_id VARCHAR(255),
  link_attempt_id VARCHAR(191),
  choice VARCHAR(191) NOT NULL,
  expires_at VARCHAR(40) NOT NULL,
  CONSTRAINT fk_bot_buttons_link_attempt_id FOREIGN KEY (link_attempt_id) REFERENCES link_attempts (link_attempt_id),
  CONSTRAINT fk_bot_buttons_alert_id FOREIGN KEY (alert_id) REFERENCES bot_deliveries (alert_id),
  CONSTRAINT fk_bot_buttons_request_id FOREIGN KEY (request_id) REFERENCES cleanup_requests (request_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE responses (
  response_id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  interaction_id VARCHAR(191),
  channel VARCHAR(191),
  alert_id VARCHAR(255),
  token VARCHAR(191),
  discord_user_id VARCHAR(191),
  choice VARCHAR(191) NOT NULL,
  applied BIGINT NOT NULL,
  responded_at VARCHAR(40) NOT NULL,
  resource_no BIGINT,
  github_id BIGINT NOT NULL,
  permit_id VARCHAR(191),
  blocks_auto_delete BIGINT,
  responsibility_seq BIGINT,
  CONSTRAINT uq_responses_interaction_id UNIQUE (interaction_id),
  CONSTRAINT fk_responses_token FOREIGN KEY (token) REFERENCES bot_buttons (token),
  CONSTRAINT fk_responses_alert_id FOREIGN KEY (alert_id) REFERENCES bot_deliveries (alert_id),
  CONSTRAINT fk_responses_resource_no FOREIGN KEY (resource_no) REFERENCES resources (resource_no),
  CONSTRAINT fk_responses_github_id FOREIGN KEY (github_id) REFERENCES users (github_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE decisions (
  decision_id VARCHAR(191) NOT NULL PRIMARY KEY,
  request_id VARCHAR(191) NOT NULL,
  round BIGINT NOT NULL,
  decision VARCHAR(191) NOT NULL,
  decider_github_id BIGINT NOT NULL,
  decided_at VARCHAR(40) NOT NULL,
  approval_kind VARCHAR(191),
  source VARCHAR(191) NOT NULL,
  response_id BIGINT,
  targets MEDIUMTEXT,
  CONSTRAINT uq_decisions_response_id UNIQUE (response_id),
  CONSTRAINT uq_decisions_1 UNIQUE (request_id, round),
  CONSTRAINT fk_decisions_request_id FOREIGN KEY (request_id) REFERENCES cleanup_requests (request_id),
  CONSTRAINT fk_decisions_decider_github_id FOREIGN KEY (decider_github_id) REFERENCES users (github_id),
  CONSTRAINT fk_decisions_response_id FOREIGN KEY (response_id) REFERENCES responses (response_id),
  CONSTRAINT ck_decisions_source CHECK (source IN ('discord', 'emergency_code'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE permits (
  permit_id VARCHAR(191) NOT NULL PRIMARY KEY,
  kind VARCHAR(191) NOT NULL,
  state VARCHAR(191) NOT NULL,
  action VARCHAR(191) NOT NULL,
  requester_github_id BIGINT,
  approver_github_id BIGINT,
  policy_version VARCHAR(191) NOT NULL,
  issued_at VARCHAR(40) NOT NULL,
  expires_at VARCHAR(40) NOT NULL,
  bound MEDIUMTEXT NOT NULL,
  retry_mark BIGINT NOT NULL,
  confirmed_by VARCHAR(191),
  intent_log VARCHAR(191),
  decision_id VARCHAR(191),
  expiry_alert_id VARCHAR(255),
  expiry_response_gen BIGINT,
  CONSTRAINT fk_permits_decision_id FOREIGN KEY (decision_id) REFERENCES decisions (decision_id),
  CONSTRAINT fk_permits_requester_github_id FOREIGN KEY (requester_github_id) REFERENCES users (github_id),
  CONSTRAINT fk_permits_approver_github_id FOREIGN KEY (approver_github_id) REFERENCES users (github_id),
  CONSTRAINT fk_permits_expiry_alert_id FOREIGN KEY (expiry_alert_id) REFERENCES bot_deliveries (alert_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE permit_resources (
  permit_id VARCHAR(191) NOT NULL,
  resource_no BIGINT NOT NULL,
  active_resource_no BIGINT,
  PRIMARY KEY (permit_id, resource_no),
  CONSTRAINT uq_permit_resources_active_resource_no UNIQUE (active_resource_no),
  CONSTRAINT fk_permit_resources_permit_id FOREIGN KEY (permit_id) REFERENCES permits (permit_id),
  CONSTRAINT fk_permit_resources_resource_no FOREIGN KEY (resource_no) REFERENCES resources (resource_no),
  CONSTRAINT ck_permit_resources_active CHECK (active_resource_no IS NULL OR active_resource_no = resource_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE db_restores (
  restored_at VARCHAR(40) NOT NULL PRIMARY KEY,
  resumed_at VARCHAR(40)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE bot_delivery_reports (
  report_id VARCHAR(191) NOT NULL PRIMARY KEY,
  notice_id VARCHAR(191) NOT NULL,
  channel_id VARCHAR(191) NOT NULL,
  message_id VARCHAR(191) NOT NULL,
  reported_at VARCHAR(40) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE bot_heartbeat (
  bot_id VARCHAR(191) NOT NULL PRIMARY KEY,
  last_seen_at VARCHAR(40)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE bot_lease (
  lease_name VARCHAR(191) NOT NULL PRIMARY KEY,
  holder_token VARCHAR(191),
  lease_expires_at VARCHAR(40)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE access_revocations (
  revocation_id VARCHAR(191) NOT NULL PRIMARY KEY,
  team_id VARCHAR(191) NOT NULL,
  github_id BIGINT NOT NULL,
  cloud_account_id VARCHAR(64) NOT NULL,
  state VARCHAR(191) NOT NULL,
  attempts BIGINT NOT NULL,
  created_at VARCHAR(40) NOT NULL,
  verified_at VARCHAR(40),
  CONSTRAINT fk_access_revocations_team_id FOREIGN KEY (team_id) REFERENCES teams (team_id),
  CONSTRAINT fk_access_revocations_github_id FOREIGN KEY (github_id) REFERENCES users (github_id),
  CONSTRAINT fk_access_revocations_cloud_account_id FOREIGN KEY (cloud_account_id) REFERENCES cloud_accounts (cloud_account_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE guard_epoch (
  scope VARBINARY(255) PRIMARY KEY,
  generation BIGINT NOT NULL,
  tail BIGINT NOT NULL,
  ready INT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE guard_request (
  scope VARBINARY(255),
  request_id VARBINARY(255),
  generation BIGINT NOT NULL,
  PRIMARY KEY (scope, request_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE guard_claim (
  scope VARBINARY(255),
  resource VARBINARY(255),
  request_id VARBINARY(255) NOT NULL,
  PRIMARY KEY (scope, resource)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE guard_inflight (
  scope VARBINARY(255),
  claim_id VARBINARY(255),
  resource VARBINARY(255) NOT NULL,
  state VARCHAR(16) NOT NULL,
  PRIMARY KEY (scope, claim_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE web_slots (
  token VARCHAR(191) NOT NULL PRIMARY KEY,
  category VARCHAR(191) NOT NULL,
  issued DOUBLE NOT NULL,
  active BIGINT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX ix_web_slots_category_issued ON web_slots (category, issued);

CREATE TABLE ops_watches (
  watch_id VARCHAR(191) NOT NULL PRIMARY KEY,
  plan_id VARCHAR(255) NOT NULL,
  repo VARCHAR(191) NOT NULL,
  branch VARCHAR(255) NOT NULL,
  state VARCHAR(191) NOT NULL,
  is_public BIGINT NOT NULL,
  pending_sha VARCHAR(191),
  pending_since VARCHAR(40),
  last_seen_sha VARCHAR(191) NOT NULL,
  last_checked_at VARCHAR(40),
  head_observed_at VARCHAR(40),
  deployed_sha VARCHAR(191) NOT NULL,
  backend VARCHAR(191),
  baseline_sha VARCHAR(191) NOT NULL,
  baseline_result MEDIUMTEXT NOT NULL,
  latest_sha VARCHAR(191),
  latest_result MEDIUMTEXT,
  revision BIGINT NOT NULL,
  CONSTRAINT uq_ops_watches_plan_id UNIQUE (plan_id),
  CONSTRAINT fk_ops_watches_plan_id FOREIGN KEY (plan_id) REFERENCES plan_owners (plan_id),
  CONSTRAINT ck_ops_watches_state CHECK (state IN ('active', 'unreachable', 'closed')),
  CONSTRAINT ck_ops_watches_public CHECK (is_public IN (0, 1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE ops_notices (
  notice_id VARCHAR(191) NOT NULL PRIMARY KEY,
  watch_id VARCHAR(191) NOT NULL,
  kind VARCHAR(191) NOT NULL,
  change_key VARCHAR(191) NOT NULL,
  fields MEDIUMTEXT NOT NULL,
  baseline_sha VARCHAR(191) NOT NULL,
  created_at VARCHAR(40) NOT NULL,
  status VARCHAR(191) NOT NULL,
  superseded_at VARCHAR(40),
  delivered_at VARCHAR(40),
  response TEXT,
  reason TEXT,
  responded_by_github_id BIGINT,
  responded_at VARCHAR(40),
  CONSTRAINT fk_ops_notices_watch_id FOREIGN KEY (watch_id) REFERENCES ops_watches (watch_id),
  CONSTRAINT fk_ops_notices_responded_by_github_id FOREIGN KEY (responded_by_github_id) REFERENCES users (github_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE ops_history (
  seq BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  watch_id VARCHAR(191) NOT NULL,
  baseline_sha VARCHAR(191) NOT NULL,
  sha VARCHAR(191) NOT NULL,
  observed_at VARCHAR(40) NOT NULL,
  changes MEDIUMTEXT NOT NULL,
  CONSTRAINT fk_ops_history_watch_id FOREIGN KEY (watch_id) REFERENCES ops_watches (watch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- 외래 키가 고리를 이루는 자리(teams↔enrollments, decisions→responses→permits→decisions)는 표를 만든 뒤에 건다
ALTER TABLE responses ADD CONSTRAINT fk_responses_permit_id FOREIGN KEY (permit_id) REFERENCES permits (permit_id);

-- 외래 키가 고리를 이루는 자리(teams↔enrollments, decisions→responses→permits→decisions)는 표를 만든 뒤에 건다
ALTER TABLE teams ADD CONSTRAINT fk_teams_admin_enrollment_id FOREIGN KEY (admin_enrollment_id) REFERENCES enrollments (enrollment_id);
