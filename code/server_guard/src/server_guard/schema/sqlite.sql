-- CPC 공용 DB DDL (SQLite) — 초안, 운영에 실행하지 않음
-- 기준: docs/erd/cpc-db-erd.dbml (표 41개·외래 키 67개, D-144·D-145, 팀 합의 미확인). 빈 DB에 한 번 실행한다.
-- 「소유자 리뷰 전」 표는 D-131 ⑥에 따라 확정하지 않았다. guard_* 4개는 지금 코드의 정의 그대로다.
-- 시각은 UTC ISO 8601 글자다. 금액은 글자로 저장하고 합계는 접근 층에서 낸다. 연결마다 PRAGMA foreign_keys = ON 이 필요하다.

CREATE TABLE institutions (
  institution_id TEXT NOT NULL PRIMARY KEY,
  name TEXT,
  mode TEXT,
  tag_prefix TEXT,
  verify_status TEXT,
  default_retention_days INTEGER,
  member_cap INTEGER,
  notice_pct INTEGER,
  warn_pct INTEGER,
  block_pct INTEGER,
  stop_pct INTEGER,
  auto_stop_enabled INTEGER,
  created_at TEXT,
  CONSTRAINT ck_institutions_auto_stop CHECK (auto_stop_enabled IN (0, 1))
);

CREATE TABLE cloud_accounts (
  cloud_account_id TEXT NOT NULL PRIMARY KEY,
  institution_id TEXT NOT NULL,
  provider TEXT,
  account_ref TEXT,
  external_id TEXT,
  read_role_ref TEXT,
  delete_role_ref TEXT,
  tag_role_ref TEXT,
  template_version TEXT,
  checked_at TEXT,
  check_result TEXT,
  connection_version INTEGER NOT NULL,
  region TEXT,
  disconnected_at TEXT,
  CONSTRAINT uq_cloud_accounts_external_id UNIQUE (external_id),
  CONSTRAINT uq_cloud_accounts_1 UNIQUE (provider, account_ref),
  CONSTRAINT fk_cloud_accounts_institution_id FOREIGN KEY (institution_id) REFERENCES institutions (institution_id)
);

CREATE TABLE courses (
  course_id TEXT NOT NULL PRIMARY KEY,
  institution_id TEXT NOT NULL,
  name TEXT,
  course_tag TEXT,
  starts_on TEXT,
  ends_on TEXT,
  budget_limit_usd TEXT,
  CONSTRAINT fk_courses_institution_id FOREIGN KEY (institution_id) REFERENCES institutions (institution_id)
);

CREATE TABLE teams (
  team_id TEXT NOT NULL PRIMARY KEY,
  institution_id TEXT NOT NULL,
  course_id TEXT,
  name TEXT,
  group_tag TEXT,
  admin_enrollment_id TEXT,
  admin_generation INTEGER NOT NULL,
  approver_channel_id TEXT,
  team_channel_id TEXT,
  approver_set_version INTEGER NOT NULL,
  CONSTRAINT uq_teams_admin_enrollment_id UNIQUE (admin_enrollment_id),
  CONSTRAINT fk_teams_institution_id FOREIGN KEY (institution_id) REFERENCES institutions (institution_id),
  CONSTRAINT fk_teams_course_id FOREIGN KEY (course_id) REFERENCES courses (course_id),
  CONSTRAINT fk_teams_admin_enrollment_id FOREIGN KEY (admin_enrollment_id) REFERENCES enrollments (enrollment_id)
);

CREATE TABLE users (
  github_id INTEGER NOT NULL PRIMARY KEY,
  login TEXT,
  first_seen TEXT,
  last_seen TEXT,
  revoke_epoch INTEGER NOT NULL,
  link_version INTEGER NOT NULL,
  first_link_version INTEGER
);

CREATE TABLE members (
  member_id TEXT NOT NULL PRIMARY KEY,
  institution_id TEXT NOT NULL,
  github_id INTEGER,
  role TEXT,
  status TEXT,
  joined_at TEXT,
  membership_version INTEGER NOT NULL,
  CONSTRAINT uq_members_1 UNIQUE (institution_id, github_id),
  CONSTRAINT fk_members_institution_id FOREIGN KEY (institution_id) REFERENCES institutions (institution_id),
  CONSTRAINT fk_members_github_id FOREIGN KEY (github_id) REFERENCES users (github_id)
);

CREATE TABLE enrollments (
  enrollment_id TEXT NOT NULL PRIMARY KEY,
  member_id TEXT NOT NULL,
  team_id TEXT NOT NULL,
  team_role TEXT,
  status TEXT,
  enrolled_at TEXT,
  active_member_id TEXT,
  link_notice_confirmed_at TEXT,
  link_notice_version INTEGER,
  CONSTRAINT uq_enrollments_active_member_id UNIQUE (active_member_id),
  CONSTRAINT fk_enrollments_member_id FOREIGN KEY (member_id) REFERENCES members (member_id),
  CONSTRAINT fk_enrollments_team_id FOREIGN KEY (team_id) REFERENCES teams (team_id),
  CONSTRAINT fk_enrollments_active_member_id FOREIGN KEY (active_member_id) REFERENCES members (member_id),
  CONSTRAINT ck_enrollments_active CHECK (active_member_id IS NULL OR active_member_id = member_id)
);

CREATE TABLE invites (
  invite_id TEXT NOT NULL PRIMARY KEY,
  institution_id TEXT NOT NULL,
  course_id TEXT,
  team_id TEXT,
  grant_role TEXT,
  token_hash TEXT,
  created_by TEXT NOT NULL,
  expires_at TEXT,
  used_at TEXT,
  used_by_github_id INTEGER,
  CONSTRAINT uq_invites_token_hash UNIQUE (token_hash),
  CONSTRAINT fk_invites_institution_id FOREIGN KEY (institution_id) REFERENCES institutions (institution_id),
  CONSTRAINT fk_invites_course_id FOREIGN KEY (course_id) REFERENCES courses (course_id),
  CONSTRAINT fk_invites_team_id FOREIGN KEY (team_id) REFERENCES teams (team_id),
  CONSTRAINT fk_invites_created_by FOREIGN KEY (created_by) REFERENCES members (member_id)
);

CREATE TABLE consents (
  consent_id TEXT NOT NULL PRIMARY KEY,
  member_id TEXT NOT NULL,
  kind TEXT,
  text_version TEXT,
  agreed_at TEXT,
  withdrawn_at TEXT,
  CONSTRAINT fk_consents_member_id FOREIGN KEY (member_id) REFERENCES members (member_id)
);

CREATE TABLE usage_records (
  usage_id TEXT NOT NULL PRIMARY KEY,
  member_id TEXT,
  team_id TEXT,
  cloud_account_id TEXT,
  plan_id TEXT,
  resource_id TEXT,
  resource_kind TEXT,
  started_at TEXT,
  ended_at TEXT,
  size_gb REAL,
  region TEXT,
  location TEXT,
  spec TEXT,
  event_source TEXT,
  collected_at TEXT,
  state TEXT,
  CONSTRAINT fk_usage_records_member_id FOREIGN KEY (member_id) REFERENCES members (member_id),
  CONSTRAINT fk_usage_records_team_id FOREIGN KEY (team_id) REFERENCES teams (team_id),
  CONSTRAINT fk_usage_records_cloud_account_id FOREIGN KEY (cloud_account_id) REFERENCES cloud_accounts (cloud_account_id)
);

CREATE TABLE usage_events (
  usage_event_id TEXT NOT NULL PRIMARY KEY,
  cloud_account_id TEXT NOT NULL,
  location TEXT NOT NULL,
  resource_id TEXT NOT NULL,
  resource_kind TEXT NOT NULL,
  event_type TEXT NOT NULL,
  occurred_at TEXT NOT NULL,
  collected_at TEXT,
  event_source TEXT,
  details TEXT,
  CONSTRAINT uq_usage_events_1 UNIQUE (cloud_account_id, location, resource_kind, resource_id, event_type, occurred_at),
  CONSTRAINT fk_usage_events_cloud_account_id FOREIGN KEY (cloud_account_id) REFERENCES cloud_accounts (cloud_account_id)
);

CREATE TABLE llm_usage_records (
  llm_usage_id TEXT NOT NULL PRIMARY KEY,
  request_id TEXT NOT NULL,
  github_id INTEGER,
  member_id TEXT,
  team_id TEXT,
  course_id TEXT,
  model TEXT,
  input_tokens INTEGER,
  output_tokens INTEGER,
  cost_usd TEXT,
  pricing_version TEXT,
  reserved_cost_usd TEXT NOT NULL,
  adjusted_cost_usd TEXT,
  state TEXT NOT NULL,
  slot_released_at TEXT,
  called_at TEXT NOT NULL,
  CONSTRAINT uq_llm_usage_records_request_id UNIQUE (request_id),
  CONSTRAINT fk_llm_usage_records_github_id FOREIGN KEY (github_id) REFERENCES users (github_id),
  CONSTRAINT fk_llm_usage_records_member_id FOREIGN KEY (member_id) REFERENCES members (member_id),
  CONSTRAINT fk_llm_usage_records_team_id FOREIGN KEY (team_id) REFERENCES teams (team_id),
  CONSTRAINT fk_llm_usage_records_course_id FOREIGN KEY (course_id) REFERENCES courses (course_id)
);

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE audit_view (
  seq INTEGER NOT NULL,
  ts TEXT NOT NULL,
  event TEXT NOT NULL,
  request_id TEXT NOT NULL,
  resource_id TEXT NOT NULL,
  actor TEXT NOT NULL,
  code TEXT NOT NULL,
  details TEXT NOT NULL,
  prev TEXT NOT NULL,
  hash TEXT NOT NULL,
  actor_id TEXT NOT NULL,
  team_id TEXT,
  course_id TEXT,
  role_session_name TEXT,
  actor_org_id TEXT NOT NULL,
  subject_org_id TEXT NOT NULL,
  schema_version INTEGER NOT NULL,
  cloud_provider TEXT,
  cloud_account_id TEXT,
  region TEXT,
  resource_type TEXT,
  PRIMARY KEY (seq),
  CONSTRAINT ck_audit_view_ids CHECK (actor_id <> '' AND actor_org_id <> '' AND subject_org_id <> ''),
  CONSTRAINT ck_audit_view_schema CHECK (schema_version >= 1)
);

CREATE TABLE oauth_states (
  state_hash TEXT NOT NULL PRIMARY KEY,
  expires_at TEXT
);

CREATE TABLE sessions (
  token_hash TEXT NOT NULL PRIMARY KEY,
  github_id INTEGER,
  expires_at TEXT,
  member_id TEXT,
  issued_at TEXT,
  last_seen_at TEXT,
  revoke_epoch INTEGER,
  CONSTRAINT fk_sessions_github_id FOREIGN KEY (github_id) REFERENCES users (github_id)
);

CREATE TABLE plan_owners (
  plan_id TEXT NOT NULL PRIMARY KEY,
  github_id INTEGER,
  created_at TEXT,
  member_id TEXT,
  team_id TEXT,
  course_id TEXT,
  cloud_account_id TEXT,
  is_migrated INTEGER NOT NULL,
  CONSTRAINT fk_plan_owners_github_id FOREIGN KEY (github_id) REFERENCES users (github_id),
  CONSTRAINT fk_plan_owners_member_id FOREIGN KEY (member_id) REFERENCES members (member_id),
  CONSTRAINT fk_plan_owners_cloud_account_id FOREIGN KEY (cloud_account_id) REFERENCES cloud_accounts (cloud_account_id),
  CONSTRAINT fk_plan_owners_team_id FOREIGN KEY (team_id) REFERENCES teams (team_id),
  CONSTRAINT fk_plan_owners_course_id FOREIGN KEY (course_id) REFERENCES courses (course_id),
  CONSTRAINT ck_plan_owners_migrated CHECK (is_migrated IN (0, 1))
);

CREATE TABLE resources (
  resource_no INTEGER PRIMARY KEY AUTOINCREMENT,
  cloud_account_id TEXT NOT NULL,
  location TEXT NOT NULL,
  resource_type TEXT NOT NULL,
  resource_id TEXT NOT NULL,
  plan_id TEXT,
  responsible_github_id INTEGER,
  responsibility_seq INTEGER,
  assigned_at TEXT,
  response_gen INTEGER NOT NULL,
  first_seen_at TEXT,
  ask_again_at TEXT,
  expires_at TEXT,
  CONSTRAINT uq_resources_1 UNIQUE (cloud_account_id, location, resource_type, resource_id),
  CONSTRAINT fk_resources_plan_id FOREIGN KEY (plan_id) REFERENCES plan_owners (plan_id),
  CONSTRAINT fk_resources_cloud_account_id FOREIGN KEY (cloud_account_id) REFERENCES cloud_accounts (cloud_account_id),
  CONSTRAINT fk_resources_responsible_github_id FOREIGN KEY (responsible_github_id) REFERENCES users (github_id)
);

CREATE TABLE history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT,
  kind TEXT,
  mode TEXT,
  project TEXT,
  plan_id TEXT,
  status TEXT,
  detail TEXT,
  github_id INTEGER,
  CONSTRAINT fk_history_github_id FOREIGN KEY (github_id) REFERENCES users (github_id)
);

CREATE TABLE account_links (
  discord_user_id TEXT NOT NULL PRIMARY KEY,
  verify_method TEXT,
  verified_at TEXT,
  github_id INTEGER NOT NULL,
  CONSTRAINT fk_account_links_github_id FOREIGN KEY (github_id) REFERENCES users (github_id)
);

CREATE TABLE link_attempts (
  link_attempt_id TEXT NOT NULL PRIMARY KEY,
  github_id INTEGER NOT NULL,
  kind TEXT,
  discord_user_id TEXT,
  expires_at TEXT,
  status TEXT,
  confirmed_at TEXT,
  active_github_id INTEGER,
  old_discord_user_id TEXT,
  old_confirmed_at TEXT,
  new_confirmed_at TEXT,
  session_hash TEXT,
  state_hash TEXT,
  CONSTRAINT uq_link_attempts_active_github_id UNIQUE (active_github_id),
  CONSTRAINT fk_link_attempts_github_id FOREIGN KEY (github_id) REFERENCES users (github_id),
  CONSTRAINT fk_link_attempts_active_github_id FOREIGN KEY (active_github_id) REFERENCES users (github_id),
  CONSTRAINT ck_link_attempts_active CHECK (active_github_id IS NULL OR active_github_id = github_id)
);

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE cleanup_requests (
  request_id TEXT NOT NULL PRIMARY KEY,
  plan_id TEXT NOT NULL,
  requester_github_id INTEGER NOT NULL,
  action TEXT NOT NULL,
  policy_version TEXT NOT NULL,
  state TEXT NOT NULL,
  version INTEGER NOT NULL,
  requested_at TEXT NOT NULL,
  expires_at TEXT,
  CONSTRAINT fk_cleanup_requests_plan_id FOREIGN KEY (plan_id) REFERENCES plan_owners (plan_id),
  CONSTRAINT fk_cleanup_requests_requester_github_id FOREIGN KEY (requester_github_id) REFERENCES users (github_id),
  CONSTRAINT ck_cleanup_requests_state CHECK (state IN ('active', 'closing', 'closed'))
);

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE cleanup_request_resources (
  request_id TEXT NOT NULL,
  resource_no INTEGER NOT NULL,
  active_resource_no INTEGER,
  PRIMARY KEY (request_id, resource_no),
  CONSTRAINT uq_cleanup_request_resources_active_resource_no UNIQUE (active_resource_no),
  CONSTRAINT fk_cleanup_request_resources_request_id FOREIGN KEY (request_id) REFERENCES cleanup_requests (request_id),
  CONSTRAINT fk_cleanup_request_resources_resource_no FOREIGN KEY (resource_no) REFERENCES resources (resource_no),
  CONSTRAINT ck_cleanup_request_resources_active CHECK (active_resource_no IS NULL OR active_resource_no = resource_no)
);

CREATE TABLE bot_deliveries (
  alert_id TEXT NOT NULL PRIMARY KEY,
  alert_key TEXT NOT NULL,
  team_id TEXT,
  resource_no INTEGER,
  resource_kind TEXT,
  creator_seq INTEGER,
  state TEXT,
  kind TEXT,
  expires_on TEXT,
  channel_id TEXT,
  message_id TEXT,
  requester_github_id INTEGER,
  discord_user_id TEXT,
  link_version INTEGER,
  response_gen INTEGER,
  approver_set_version INTEGER,
  claim_owner TEXT,
  claimed_at TEXT,
  first_claimed_at TEXT,
  available_at TEXT,
  sent_at TEXT,
  response_code INTEGER,
  verified_at TEXT,
  check_started_at TEXT,
  escalated_at TEXT,
  CONSTRAINT uq_bot_deliveries_alert_key UNIQUE (alert_key),
  CONSTRAINT fk_bot_deliveries_team_id FOREIGN KEY (team_id) REFERENCES teams (team_id),
  CONSTRAINT fk_bot_deliveries_resource_no FOREIGN KEY (resource_no) REFERENCES resources (resource_no),
  CONSTRAINT fk_bot_deliveries_requester_github_id FOREIGN KEY (requester_github_id) REFERENCES users (github_id)
);

CREATE TABLE bot_buttons (
  token TEXT NOT NULL PRIMARY KEY,
  request_id TEXT,
  request_version INTEGER,
  alert_id TEXT,
  link_attempt_id TEXT,
  choice TEXT,
  expires_at TEXT,
  CONSTRAINT fk_bot_buttons_link_attempt_id FOREIGN KEY (link_attempt_id) REFERENCES link_attempts (link_attempt_id),
  CONSTRAINT fk_bot_buttons_alert_id FOREIGN KEY (alert_id) REFERENCES bot_deliveries (alert_id),
  CONSTRAINT fk_bot_buttons_request_id FOREIGN KEY (request_id) REFERENCES cleanup_requests (request_id)
);

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE responses (
  response_id INTEGER PRIMARY KEY AUTOINCREMENT,
  interaction_id TEXT,
  channel TEXT,
  alert_id TEXT,
  token TEXT,
  discord_user_id TEXT,
  choice TEXT,
  applied INTEGER,
  responded_at TEXT,
  resource_no INTEGER,
  github_id INTEGER,
  permit_id TEXT,
  blocks_auto_delete INTEGER,
  responsibility_seq INTEGER,
  CONSTRAINT uq_responses_interaction_id UNIQUE (interaction_id),
  CONSTRAINT fk_responses_token FOREIGN KEY (token) REFERENCES bot_buttons (token),
  CONSTRAINT fk_responses_alert_id FOREIGN KEY (alert_id) REFERENCES bot_deliveries (alert_id),
  CONSTRAINT fk_responses_resource_no FOREIGN KEY (resource_no) REFERENCES resources (resource_no),
  CONSTRAINT fk_responses_github_id FOREIGN KEY (github_id) REFERENCES users (github_id),
  CONSTRAINT fk_responses_permit_id FOREIGN KEY (permit_id) REFERENCES permits (permit_id)
);

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE decisions (
  decision_id TEXT NOT NULL PRIMARY KEY,
  request_id TEXT NOT NULL,
  round INTEGER NOT NULL,
  decision TEXT NOT NULL,
  decider_github_id INTEGER NOT NULL,
  decided_at TEXT NOT NULL,
  approval_kind TEXT,
  source TEXT NOT NULL,
  response_id INTEGER,
  targets TEXT,
  CONSTRAINT uq_decisions_response_id UNIQUE (response_id),
  CONSTRAINT uq_decisions_1 UNIQUE (request_id, round),
  CONSTRAINT fk_decisions_request_id FOREIGN KEY (request_id) REFERENCES cleanup_requests (request_id),
  CONSTRAINT fk_decisions_decider_github_id FOREIGN KEY (decider_github_id) REFERENCES users (github_id),
  CONSTRAINT fk_decisions_response_id FOREIGN KEY (response_id) REFERENCES responses (response_id),
  CONSTRAINT ck_decisions_source CHECK (source IN ('discord', 'emergency_code'))
);

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE permits (
  permit_id TEXT NOT NULL PRIMARY KEY,
  kind TEXT,
  state TEXT,
  action TEXT,
  requester_github_id INTEGER,
  approver_github_id INTEGER,
  policy_version TEXT,
  issued_at TEXT,
  expires_at TEXT,
  bound TEXT,
  retry_mark INTEGER,
  intent_log TEXT,
  decision_id TEXT,
  expiry_alert_id TEXT,
  expiry_response_gen INTEGER,
  CONSTRAINT fk_permits_decision_id FOREIGN KEY (decision_id) REFERENCES decisions (decision_id),
  CONSTRAINT fk_permits_requester_github_id FOREIGN KEY (requester_github_id) REFERENCES users (github_id),
  CONSTRAINT fk_permits_approver_github_id FOREIGN KEY (approver_github_id) REFERENCES users (github_id),
  CONSTRAINT fk_permits_expiry_alert_id FOREIGN KEY (expiry_alert_id) REFERENCES bot_deliveries (alert_id)
);

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE permit_resources (
  permit_id TEXT NOT NULL,
  resource_no INTEGER NOT NULL,
  active_resource_no INTEGER,
  PRIMARY KEY (permit_id, resource_no),
  CONSTRAINT uq_permit_resources_active_resource_no UNIQUE (active_resource_no),
  CONSTRAINT fk_permit_resources_permit_id FOREIGN KEY (permit_id) REFERENCES permits (permit_id),
  CONSTRAINT fk_permit_resources_resource_no FOREIGN KEY (resource_no) REFERENCES resources (resource_no),
  CONSTRAINT ck_permit_resources_active CHECK (active_resource_no IS NULL OR active_resource_no = resource_no)
);

-- 소유자 리뷰 전(D-131 ⑥)
CREATE TABLE db_restores (
  restored_at TEXT NOT NULL PRIMARY KEY
);

CREATE TABLE bot_delivery_reports (
  report_id TEXT NOT NULL PRIMARY KEY,
  notice_id TEXT NOT NULL,
  channel_id TEXT NOT NULL,
  message_id TEXT NOT NULL,
  reported_at TEXT NOT NULL
);

CREATE TABLE bot_heartbeat (
  bot_id TEXT NOT NULL PRIMARY KEY,
  last_seen_at TEXT
);

CREATE TABLE bot_lease (
  lease_name TEXT NOT NULL PRIMARY KEY,
  holder_token TEXT,
  renewed_at TEXT,
  lease_expires_at TEXT
);

CREATE TABLE access_revocations (
  revocation_id TEXT NOT NULL PRIMARY KEY,
  team_id TEXT NOT NULL,
  github_id INTEGER NOT NULL,
  cloud_account_id TEXT NOT NULL,
  state TEXT NOT NULL,
  attempts INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  verified_at TEXT,
  CONSTRAINT fk_access_revocations_team_id FOREIGN KEY (team_id) REFERENCES teams (team_id),
  CONSTRAINT fk_access_revocations_github_id FOREIGN KEY (github_id) REFERENCES users (github_id),
  CONSTRAINT fk_access_revocations_cloud_account_id FOREIGN KEY (cloud_account_id) REFERENCES cloud_accounts (cloud_account_id)
);

CREATE TABLE guard_epoch (
  scope BLOB PRIMARY KEY,
  generation INTEGER NOT NULL,
  tail INTEGER NOT NULL,
  ready INTEGER NOT NULL
);

CREATE TABLE guard_request (
  scope BLOB,
  request_id BLOB,
  generation INTEGER NOT NULL,
  PRIMARY KEY (scope, request_id)
);

CREATE TABLE guard_claim (
  scope BLOB,
  resource BLOB,
  request_id BLOB NOT NULL,
  PRIMARY KEY (scope, resource)
);

CREATE TABLE guard_inflight (
  scope BLOB,
  claim_id BLOB,
  resource BLOB NOT NULL,
  state TEXT NOT NULL,
  PRIMARY KEY (scope, claim_id)
);

CREATE TABLE web_slots (
  token TEXT NOT NULL PRIMARY KEY,
  category TEXT NOT NULL,
  issued REAL NOT NULL,
  active INTEGER NOT NULL
);

CREATE INDEX ix_web_slots_category_issued ON web_slots (category, issued);

CREATE TABLE ops_watches (
  watch_id TEXT NOT NULL PRIMARY KEY,
  plan_id TEXT NOT NULL,
  repo TEXT NOT NULL,
  branch TEXT NOT NULL,
  state TEXT NOT NULL,
  is_public INTEGER NOT NULL,
  pending_sha TEXT,
  pending_since TEXT,
  last_seen_sha TEXT NOT NULL,
  last_checked_at TEXT,
  head_observed_at TEXT,
  deployed_sha TEXT NOT NULL,
  baseline_sha TEXT NOT NULL,
  baseline_result TEXT NOT NULL,
  latest_sha TEXT,
  latest_result TEXT,
  revision INTEGER NOT NULL,
  CONSTRAINT fk_ops_watches_plan_id FOREIGN KEY (plan_id) REFERENCES plan_owners (plan_id),
  CONSTRAINT ck_ops_watches_state CHECK (state IN ('active', 'unreachable', 'closed')),
  CONSTRAINT ck_ops_watches_public CHECK (is_public IN (0, 1))
);

CREATE TABLE ops_notices (
  notice_id TEXT NOT NULL PRIMARY KEY,
  watch_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  change_key TEXT NOT NULL,
  fields TEXT NOT NULL,
  baseline_sha TEXT NOT NULL,
  created_at TEXT NOT NULL,
  status TEXT NOT NULL,
  superseded_at TEXT,
  delivered_at TEXT,
  response TEXT,
  reason TEXT,
  responded_by_github_id INTEGER,
  responded_at TEXT,
  CONSTRAINT fk_ops_notices_watch_id FOREIGN KEY (watch_id) REFERENCES ops_watches (watch_id),
  CONSTRAINT fk_ops_notices_responded_by_github_id FOREIGN KEY (responded_by_github_id) REFERENCES users (github_id)
);

CREATE TABLE ops_history (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  watch_id TEXT NOT NULL,
  baseline_sha TEXT NOT NULL,
  sha TEXT NOT NULL,
  observed_at TEXT NOT NULL,
  changes TEXT NOT NULL,
  CONSTRAINT fk_ops_history_watch_id FOREIGN KEY (watch_id) REFERENCES ops_watches (watch_id)
);
