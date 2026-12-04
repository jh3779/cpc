"""웹 실제 배포 모드의 처음 설정 마법사(scripts/web_aws_setup.sh)와 실행기(scripts/web_aws_start.sh) — 가짜 `aws` 명령으로만 시험한다(AWS를 부르지 않는다).

지키는 것: ① 읽기 명령만 부른다(만들거나 바꾸는 명령이 오면 가짜가 실패한다) ② 계정 번호는 프로파일로 알아내고 화면에는 끝 4자리만 보인다
③ 사람이 확인하지 않으면(계정·저장) 파일을 쓰지 않는다 ④ 붙여 넣은 값은 형식·계정이 맞을 때만 쓴다(셸에서 읽는 파일이라 다른 글자를 막는다)
⑤ 파일은 권한 600 ⑥ 실행기는 설정이 없으면 마법사를 부르고, 승인 파일을 만든 뒤 설정 확인만 하고 끝낼 수 있다(SG_DRY=1)."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
ACCT = "123456789012"
MFA = f"arn:aws:iam::{ACCT}:mfa/sg-tester"
READ_ONLY = {"configure list-profiles", "sts get-caller-identity", "iam list-mfa-devices", "iam list-role-policies", "cloudformation describe-stacks"}
CREATE = "cloudformation deploy"                    # 유일한 쓰기 — 소유자가 관리자 프로파일과 `create`를 직접 고른 뒤에만

FAKE_AWS = r"""#!/bin/bash
# 가짜 aws: 읽기 명령과 스택 만들기만 답한다. 그 밖의 명령은 기록하고 실패한다. 프로파일·--query 값으로 답을 고른다.
echo "$*" >> "$FAKE_LOG"
prof=""; q=""; prev=""
for a in "$@"; do case "$prev" in --profile) prof="$a" ;; --query) q="$a" ;; esac; prev="$a"; done
case "$1 $2" in
  "configure list-profiles") printf '%b' "${FAKE_PROFILES}" ;;
  "sts get-caller-identity")
    [ -n "${FAKE_ACCT}" ] || exit 255
    if [ "$prof" = "admin" ]; then arn="${FAKE_ADMIN_ARN:-arn:aws:iam::${FAKE_ACCT}:user/cpc-admin}"; else arn="${FAKE_TESTER_ARN:-arn:aws:iam::${FAKE_ACCT}:user/sg-tester}"; fi
    case "$q" in Account) echo "${FAKE_ACCT}" ;; Arn) echo "$arn" ;; *) exit 98 ;; esac ;;
  "iam list-role-policies") { [ "${FAKE_ROLE_OK:-1}" = 1 ] || [ -f "${FAKE_LOG}.created" ]; } && echo "sg-start-v03" || exit 254 ;;
  "iam list-mfa-devices") if [ "$prof" = "admin" ]; then v="${FAKE_MFA_ADMIN:-}"; else v="${FAKE_MFA}"; fi; [ -n "$v" ] && printf '%b\n' "$v" || exit 254 ;;
  "cloudformation deploy") touch "${FAKE_LOG}.created" ;;
  "cloudformation describe-stacks")
    case "$q" in *StartRoleArn*) echo "arn:aws:iam::${FAKE_ACCT}:role/sg-start-test" ;; *StartBoundaryArn*) echo "arn:aws:iam::${FAKE_ACCT}:policy/sg-start-boundary" ;; esac ;;
  *) echo "FORBIDDEN $*" >> "$FAKE_LOG"; exit 99 ;;
esac
"""
TEMPLATE_REL = "docs/02_technical-design/policies/CFN템플릿-시작용-v01.json"


@pytest.fixture
def world(tmp_path):
    """임시 저장소 뿌리(스크립트 두 개 + 코드 폴더 모양)와 가짜 aws·HOME."""
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    (root / "code/server_guard/src/server_guard").mkdir(parents=True)
    for name in ("web_aws_setup.sh", "web_aws_start.sh"):
        shutil.copy(REPO / "scripts" / name, root / "scripts" / name)
    (root / TEMPLATE_REL).parent.mkdir(parents=True)
    shutil.copy(REPO / TEMPLATE_REL, root / TEMPLATE_REL)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    aws = bin_dir / "aws"
    aws.write_text(FAKE_AWS, encoding="utf-8")
    aws.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8", "FAKE_LOG": str(tmp_path / "aws.log"),
           "FAKE_PROFILES": "default\\nsg-tester\\n", "FAKE_ACCT": ACCT, "FAKE_MFA": MFA, "SG_SETUP_RETRY_SLEEP": "0"}
    return {"root": root, "home": home, "env": env, "log": tmp_path / "aws.log", "out": home / ".config/server-guard/aws-start.env"}


def run(world, script: str, answers: str, **env) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/bash", str(world["root"] / "scripts" / script)], input=answers, capture_output=True, text=True,
                          env={**world["env"], **env}, timeout=30)


def calls(world) -> list[str]:
    return world["log"].read_text(encoding="utf-8").splitlines() if world["log"].exists() else []


def assert_read_only(world):
    for line in calls(world):
        assert not line.startswith("FORBIDDEN") and " ".join(line.split()[:2]) in READ_ONLY, line


def creates(world) -> list[str]:
    return [c for c in calls(world) if c.startswith(CREATE)]


def parsed(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("export "):
            key, _, value = line[len("export "):].partition("=")
            out[key] = value
    return out


def test_the_wizard_writes_the_settings_after_two_confirmations(world):
    r = run(world, "web_aws_setup.sh", "\ny\n\n\n")            # 프로파일 기본(sg-tester) · 계정 맞음 · MFA 장치 그대로 · 저장
    assert r.returncode == 0, r.stderr
    assert parsed(world["out"]) == {
        "SERVER_GUARD_AWS_PROFILE": "sg-tester", "SERVER_GUARD_ACCOUNT_ID": ACCT, "SERVER_GUARD_REGION": "ap-southeast-2",
        "SERVER_GUARD_MFA_SERIAL": MFA, "SERVER_GUARD_START_ROLE_ARN": f"arn:aws:iam::{ACCT}:role/sg-start-test",
        "SERVER_GUARD_START_BOUNDARY_ARN": f"arn:aws:iam::{ACCT}:policy/sg-start-boundary"}
    assert stat.S_IMODE(world["out"].stat().st_mode) == 0o600
    assert ACCT not in r.stdout + r.stderr and "********9012" in r.stdout + r.stderr   # 화면에는 끝 4자리만
    assert_read_only(world)
    assert any("--profile sg-tester" in c for c in calls(world) if c.startswith("sts"))


def test_the_written_file_works_with_the_start_script(world):
    assert run(world, "web_aws_setup.sh", "\ny\n\n\n").returncode == 0
    r = run(world, "web_aws_start.sh", "owner\n", SG_DRY="1")
    assert r.returncode == 0 and "설정 확인만 했어요" in r.stdout, r.stderr
    approval = json.loads((world["home"] / ".config/server-guard/web_deploy_approval.json").read_text(encoding="utf-8"))
    assert approval == {"decision": "D-091", "account": ACCT, "approved_by": "owner", "max_starts": 5}


def test_the_start_script_runs_the_wizard_when_there_are_no_settings(world):
    r = run(world, "web_aws_start.sh", "2\ny\n\n\nowner\n", SG_DRY="1")   # 프로파일 2번 · 계정 · MFA · 저장 · 승인자
    assert r.returncode == 0, r.stdout + r.stderr
    assert "설정 마법사" in r.stdout and parsed(world["out"])["SERVER_GUARD_AWS_PROFILE"] == "sg-tester"
    assert_read_only(world)


@pytest.mark.parametrize("answers", ["\nn\n", "\n\n", "\ny\n\nn\n"])     # 계정 아님 · 계정 확인을 빈 줄로(기본 아니오) · 저장 안 함
def test_without_both_confirmations_nothing_is_written(world, answers):
    r = run(world, "web_aws_setup.sh", answers)
    assert r.returncode != 0 and not world["out"].exists()


def test_a_pasted_device_must_be_a_device_of_the_same_account(world):
    other = "arn:aws:iam::999999999999:mfa/sg-tester"                   # 자리 표시 번호(다른 계정)
    r = run(world, "web_aws_setup.sh", f"\ny\n{other}\n\n", FAKE_MFA="")
    assert r.returncode != 0 and "계정이 위 계정과 달라요" in r.stderr and not world["out"].exists()
    r = run(world, "web_aws_setup.sh", f"\ny\n{MFA}\n\n", FAKE_MFA="")
    assert r.returncode == 0 and parsed(world["out"])["SERVER_GUARD_MFA_SERIAL"] == MFA


@pytest.mark.parametrize("pasted", [f"{MFA};touch /tmp/sg-pwned", f"{MFA}$(id)", f"arn:aws:iam::{ACCT}:user/sg-tester", "sg-tester"])
def test_pasted_values_that_are_not_a_plain_device_arn_are_refused(world, pasted):
    r = run(world, "web_aws_setup.sh", f"\ny\n{pasted}\n\n", FAKE_MFA="")
    assert r.returncode != 0 and not world["out"].exists()


def test_several_devices_are_listed_masked_and_picked_by_number(world):
    second = f"arn:aws:iam::{ACCT}:mfa/phone"
    r = run(world, "web_aws_setup.sh", "\ny\n2\n\n", FAKE_MFA=f"{MFA}\\t{second}")
    assert r.returncode == 0 and parsed(world["out"])["SERVER_GUARD_MFA_SERIAL"] == second
    assert ACCT not in r.stdout + r.stderr


def test_without_profiles_it_explains_how_to_add_one_and_never_asks_for_keys(world):
    r = run(world, "web_aws_setup.sh", "", FAKE_PROFILES="")
    assert r.returncode != 0 and "aws configure --profile" in r.stderr and not world["out"].exists()


def test_a_missing_role_can_be_left_for_later_without_creating_anything(world):
    r = run(world, "web_aws_setup.sh", "\ny\nn\n\n\n", FAKE_ROLE_OK="0")   # 만들까요? → n
    assert r.returncode == 0 and "⚠️ 만들지 않았어요" in r.stdout and world["out"].exists()
    assert creates(world) == [] and assert_read_only(world) is None


def test_a_missing_role_is_created_from_the_fixed_template_with_the_chosen_admin_profile(world):
    env = {"FAKE_ROLE_OK": "0", "FAKE_PROFILES": "default\\nsg-tester\\nadmin\\n"}
    r = run(world, "web_aws_setup.sh", "sg-tester\ny\ny\nadmin\ncreate\n\n\n", **env)
    assert r.returncode == 0, r.stdout + r.stderr
    [cmd] = creates(world)
    assert "--stack-name sg-start-permissions" in cmd and "--capabilities CAPABILITY_NAMED_IAM" in cmd and "--profile admin" in cmd
    assert "--region ap-southeast-2" in cmd and "CFN템플릿-시작용-v01.json" in cmd
    log = calls(world)
    assert log.index(cmd) < max(i for i, c in enumerate(log) if c.startswith("iam list-role-policies"))   # 만든 뒤 테스터로 다시 읽어 확인
    assert "✅ 만들었어요" in r.stdout and parsed(world["out"])["SERVER_GUARD_START_ROLE_ARN"].endswith(":role/sg-start-test")
    assert ACCT not in r.stdout + r.stderr


@pytest.mark.parametrize("typed", ["yes", "y", "CREATE", ""])
def test_nothing_is_created_unless_create_is_typed(world, typed):
    env = {"FAKE_ROLE_OK": "0", "FAKE_PROFILES": "sg-tester\\nadmin\\n"}
    r = run(world, "web_aws_setup.sh", f"sg-tester\ny\ny\nadmin\n{typed}\n", **env)
    assert r.returncode != 0 and creates(world) == [] and not world["out"].exists()


@pytest.mark.parametrize("admin_arn,word", [(f"arn:aws:iam::{ACCT}:root", "root"), ("arn:aws:iam::999999999999:user/cpc-admin", "계정이 위 계정과 달라요")])
def test_root_or_another_accounts_admin_is_refused_before_creating(world, admin_arn, word):
    env = {"FAKE_ROLE_OK": "0", "FAKE_PROFILES": "sg-tester\\nadmin\\n", "FAKE_ADMIN_ARN": admin_arn}
    r = run(world, "web_aws_setup.sh", "sg-tester\ny\ny\nadmin\ncreate\n", **env)
    assert r.returncode != 0 and word in r.stderr and creates(world) == []


def test_only_the_sg_tester_user_can_be_the_testers_profile(world):
    r = run(world, "web_aws_setup.sh", "\ny\n", FAKE_TESTER_ARN=f"arn:aws:iam::{ACCT}:user/someone")
    assert r.returncode != 0 and "sg-tester" in r.stderr and not world["out"].exists()


def test_after_creating_the_admin_profile_reads_the_testers_mfa_device(world):
    env = {"FAKE_ROLE_OK": "0", "FAKE_PROFILES": "sg-tester\\nadmin\\n", "FAKE_MFA": "", "FAKE_MFA_ADMIN": MFA}
    r = run(world, "web_aws_setup.sh", "sg-tester\ny\ny\nadmin\ncreate\n\n\n", **env)
    assert r.returncode == 0, r.stderr
    assert parsed(world["out"])["SERVER_GUARD_MFA_SERIAL"] == MFA
    assert any(c.startswith("iam list-mfa-devices") and "--user-name sg-tester" in c and "--profile admin" in c for c in calls(world))


def test_an_existing_file_is_kept_unless_the_owner_says_so(world):
    world["out"].parent.mkdir(parents=True)
    world["out"].write_text("keep\n", encoding="utf-8")
    r = run(world, "web_aws_setup.sh", "\n")
    assert r.returncode == 0 and world["out"].read_text(encoding="utf-8") == "keep\n" and calls(world) == []


def test_the_start_script_names_a_missing_setting(world):
    world["out"].parent.mkdir(parents=True)
    world["out"].write_text(f"export SERVER_GUARD_ACCOUNT_ID={ACCT}\n", encoding="utf-8")
    r = run(world, "web_aws_start.sh", "", SG_DRY="1")
    assert r.returncode != 0 and "SERVER_GUARD_AWS_PROFILE" in r.stderr and "web_aws_setup.sh" in r.stderr


def test_both_scripts_parse_under_the_macos_bash():
    for name in ("web_aws_setup.sh", "web_aws_start.sh"):
        assert subprocess.run(["/bin/bash", "-n", str(REPO / "scripts" / name)], capture_output=True).returncode == 0
    assert os.access(REPO / "scripts" / "web_aws_setup.sh", os.R_OK)


def test_the_start_script_writes_no_fixed_path_in_shared_tmp():
    """#230 리뷰: 공용 /tmp의 고정 파일 이름은 다른 사용자가 미리 링크를 걸어 실행자의 파일을 덮어쓰게 할 수 있다 — 실행마다 mktemp로 만든 폴더에만 쓴다."""
    import re
    text = (REPO / "scripts" / "web_aws_start.sh").read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(r"/tmp/[A-Za-z0-9_.-]+", code), "고정된 /tmp 경로"
    assert 'mktemp -d "${TMPDIR:-/tmp}/cpc-vite.XXXXXX"' in code and '"${LOG_DIR}/vite.log"' in code
