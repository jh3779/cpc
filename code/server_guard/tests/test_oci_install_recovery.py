"""`deploy/oci/install.sh`가 도중에 끊겨도 확인을 마친 판으로 돌아가는지 본다.

스크립트를 그대로 돌리되 절대 경로는 임시 폴더로, 서버 명령(systemctl·caddy·curl 등)은 대역으로 바꾼다. 실제 systemd는 쓰지 않는다.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "deploy" / "oci" / "install.sh"
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash가 없다")

A, B = "a" * 40, "b" * 40
DOMAIN = "cpc.example.com"
# 서비스가 바뀌는 동안 스크립트가 부르는 명령들. 이 가운데 어디서 끊겨도 결과가 같아야 한다
CUTOVER = ["disable cpc-web", "stop cpc-web", "daemon-reload", "start cpc-web", "reload-or-restart caddy", "enable cpc-web"]

SHIMS = {
    "id": '[ "$1" = -u ] && echo 0; exit 0',
    "stat": "echo '0 600'",
    "systemd-run": '[ ! -e "$T/badenv" ]',
    # cutoff: 이 주소는 200을 받은 뒤 본문을 받다가 끊긴다(curl은 200을 출력하고 28로 끝난다). hang: 443이 제한 시간을 다 쓰고 답하지 않는다
    "curl": '''if [ -e "$T/cutoff" ]; then case "$*" in *"$(cat "$T/cutoff")"*) echo 200; exit 28;; esac; fi
    if [ -e "$T/hang" ]; then case "$*" in *https://*) t="$*"; t=${t#*--max-time }; t=${t%% *}; echo "$t" >> "$T/waited"; /bin/sleep "$t"; echo 000; exit 28;; esac; fi
    case "$*" in
      *https://*) if [ -e "$T/running" ] && [ "$(cat "$T/running")" != "$(cat "$T/noTLS" 2>/dev/null)" ]; then echo 200; else echo 000; fi;;
      *api/backend*) echo 401;;
      *api/auth/login*) if [ -e "$T/nologin" ] && [ "$(cat "$T/running")" = "$(cat "$T/nologin")" ]; then echo 503; else echo 302; fi;;
      *) if [ -e "$T/running" ] && [ "$(cat "$T/running")" != "$(cat "$T/bad" 2>/dev/null)" ]; then echo 200; else echo 000; fi;; esac''',
    # running: 떠 있는 판. cut: 「신호:명령」 — 그 명령을 마친 직후 설치 스크립트에 신호를 한 번 보낸다. Ctrl-C(INT)는 돌던 명령에도 함께 간다
    # nosystemd: systemd에 닿지 못해 모든 명령이 실패한다. fail: 이 명령만 실패한다
    "systemctl": '''[ ! -e "$T/nosystemd" ] || exit 1
    [ "$*" != "$(cat "$T/fail" 2>/dev/null)" ] || exit 1
    case "$*" in
      "stop cpc-web") [ -e "$T/stopfail" ] || rm -f "$T/running";;
      "start cpc-web") [ -e "$T/running" ] || basename "$(readlink "$ROOT/opt/cpc/current")" > "$T/running";;
      "enable cpc-web") touch "$T/enabled";;
      "disable cpc-web") [ -e "$ROOT/etc/systemd/system/cpc-web.service" ] || exit 1; rm -f "$T/enabled";;
      "show -p ActiveState --value cpc-web") if [ -e "$T/running" ]; then echo active; else echo inactive; fi;;
    esac
    if [ -e "$T/cut" ]; then cut=$(cat "$T/cut"); if [ "$*" = "${cut#*:}" ]; then rm "$T/cut"; kill -s "${cut%%:*}" "$PPID"
      [ "${cut%%:*}" != INT ] || kill -s INT "$$"; fi; fi
    exit 0''',
} | {name: "exit 0" for name in ("caddy", "flock", "runuser", "sha256sum", "sleep", "sync")}


def _default_signals() -> None:
    """시험을 백그라운드로 돌리면 무시로 물려받은 신호에는 bash가 trap을 걸지 못한다. 터미널에서 시작한 것처럼 되돌린다."""
    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, signal.SIG_DFL)


class Server:
    def __init__(self, tmp: Path, shims: Path):
        self.root, self.state = tmp / "root", tmp / "state"
        for folder in (self.state, self.root / "etc/cpc", self.root / "etc/systemd/system", self.root / "etc/caddy", self.root / "run"):
            folder.mkdir(parents=True)
        self.script = tmp / "install.sh"
        self.script.write_text(re.sub(r"/(?:opt/cpc|etc/|var/|run/)", lambda m: f"{self.root}{m.group(0)}", SCRIPT.read_text(encoding="utf-8")), encoding="utf-8")
        self.current, self.pending = self.root / "opt/cpc/current", self.root / "opt/cpc/installing"
        self.unit, self.caddyfile = self.root / "etc/systemd/system/cpc-web.service", self.root / "etc/caddy/Caddyfile"
        self.caddyfile.write_text("처음 설정")
        names = {"WEB_AUTH": "github", "WEB_PUBLIC_URL": f"https://{DOMAIN}", "GITHUB_CLIENT_ID": "x", "GITHUB_CLIENT_SECRET": "x",
                 "ALLOWED_GITHUB_IDS": "1", "WEB_DB": f"{self.root}/var/lib/cpc/web.db"}
        (self.root / "etc/cpc/web.env").write_text("".join(f"SERVER_GUARD_{k}={v}\n" for k, v in names.items()))
        for sha in (A, B):
            deploy = self.root / "opt/cpc/releases" / sha / "deploy"
            deploy.mkdir(parents=True)
            (deploy / "cpc-web.service").write_text(sha)
            (deploy / "Caddyfile.template").write_text(f"{sha} __DOMAIN__")
            (deploy.parent / ".ready").touch()
            (tmp / "RELEASE").write_text(sha)
            with tarfile.open(tmp / f"{sha}.tar.gz", "w:gz") as tar:
                tar.add(tmp / "RELEASE", "./RELEASE")
        self.tmp = tmp
        self.env = {"PATH": f"{shims}:{os.environ['PATH']}", "T": str(self.state), "ROOT": str(self.root), "CPC_PYTHON": sys.executable}

    def install(self, sha: str, **flags: str) -> subprocess.CompletedProcess[str]:
        """flags는 대역에 주는 상황이고 이번 실행에만 있다."""
        for name, value in flags.items():
            (self.state / name).write_text(value)
        done = subprocess.run([BASH, str(self.script), str(self.tmp / f"{sha}.tar.gz"), DOMAIN], env=self.env, capture_output=True, text=True,
                              timeout=60, preexec_fn=_default_signals)
        for name in flags:
            (self.state / name).unlink(missing_ok=True)
        return done

    def running(self) -> str | None:
        path = self.state / "running"
        return path.read_text().strip() if path.exists() else None

    def starts_on_boot(self) -> bool:
        return (self.state / "enabled").exists()

    def is_settled_on(self, sha: str) -> bool:
        return (self.running() == sha and self.starts_on_boot() and self.current.readlink().name == sha and self.unit.read_text() == sha
                and self.caddyfile.read_text().startswith(sha) and not self.pending.is_symlink())

    def is_closed(self) -> bool:
        return self.running() is None and not self.starts_on_boot() and not self.current.is_symlink() and self.caddyfile.read_text() == "처음 설정" and not self.pending.is_symlink()


@pytest.fixture(scope="module")
def shims(tmp_path_factory):
    folder = tmp_path_factory.mktemp("bin")
    for name, body in SHIMS.items():
        (folder / name).write_text(f"#!{BASH}\n{body}\n")
        (folder / name).chmod(0o755)
    return folder


@pytest.fixture
def server(tmp_path, shims):
    return Server(tmp_path, shims)


@pytest.fixture
def upgraded(server):
    done = server.install(A)
    assert done.returncode == 0, done.stderr
    assert server.is_settled_on(A)
    return server


def test_an_upgrade_and_a_failed_upgrade_leave_no_mark(upgraded):
    assert upgraded.install(B, bad=B).returncode != 0
    assert upgraded.is_settled_on(A)
    assert upgraded.install(B).returncode == 0
    assert upgraded.is_settled_on(B)


def test_a_release_that_cannot_start_a_login_is_not_kept(upgraded):
    (upgraded.state / "nologin").write_text(B)
    done = upgraded.install(B)
    assert done.returncode != 0 and "로그인 시작이 503" in done.stderr
    assert upgraded.is_settled_on(A)


@pytest.mark.parametrize("name, step", [*(("HUP", step) for step in CUTOVER), ("INT", "start cpc-web"), ("TERM", "start cpc-web")])
def test_a_dropped_session_goes_back_right_away(upgraded, name, step):
    done = upgraded.install(B, cut=f"{name}:{step}")
    assert done.returncode == 1, done.stderr
    assert upgraded.is_settled_on(A)


@pytest.mark.parametrize("step", CUTOVER)
def test_after_a_kill_the_next_run_goes_back_before_anything_else(upgraded, step):
    assert upgraded.install(B, cut=f"KILL:{step}").returncode == -9
    assert upgraded.pending.is_symlink()
    assert upgraded.install(B, badenv="1").returncode == 1        # 설치는 시작도 못 했지만 되돌리기는 끝났다
    assert upgraded.is_settled_on(A)


@pytest.mark.parametrize("step", CUTOVER[:-1])                     # 마지막 단계는 확인을 모두 마친 뒤다
def test_an_unchecked_release_does_not_start_on_boot(upgraded, step):
    upgraded.install(B, cut=f"KILL:{step}")
    assert not upgraded.starts_on_boot()


@pytest.mark.parametrize("step", CUTOVER)
def test_an_unchecked_release_never_becomes_the_one_to_go_back_to(upgraded, step):
    upgraded.install(B, cut=f"KILL:{step}")
    assert upgraded.install(B, bad=B).returncode == 1
    assert upgraded.is_settled_on(A)
    upgraded.install(B, cut=f"KILL:{step}")
    assert upgraded.install(B).returncode == 0
    assert upgraded.is_settled_on(B)


@pytest.mark.parametrize("step", CUTOVER[2:])                      # 첫 설치는 멈출 서비스가 없다
def test_a_first_install_that_was_killed_is_closed_then_installs(server, step):
    assert server.install(A, cut=f"KILL:{step}").returncode == -9
    assert server.install(A, badenv="1").returncode == 1
    assert server.is_closed()
    assert server.install(A).returncode == 0
    assert server.is_settled_on(A)


@pytest.mark.parametrize("step", ["stop cpc-web", "daemon-reload", "enable cpc-web", "start cpc-web"])
def test_going_back_can_itself_be_killed(upgraded, step):
    upgraded.install(B, cut="KILL:start cpc-web")
    assert upgraded.install(B, cut=f"KILL:{step}").returncode == -9
    assert upgraded.pending.is_symlink()
    upgraded.install(B, badenv="1")
    assert upgraded.is_settled_on(A)


def test_the_mark_stays_until_the_unchecked_release_is_really_stopped(upgraded):
    upgraded.install(B, cut="KILL:start cpc-web")
    done = upgraded.install(B, stopfail="1")
    assert done.returncode == 1 and "끝까지 되돌리지 못했다" in done.stderr and "443으로 응답한다" not in done.stderr
    assert upgraded.running() == B and upgraded.pending.is_symlink()
    upgraded.install(B, badenv="1")
    assert upgraded.is_settled_on(A)


@pytest.mark.parametrize("flags", [{"nosystemd": "1"}, {"fail": "daemon-reload"}, {"fail": "enable cpc-web"}, {"fail": "reload-or-restart caddy"}])
def test_the_mark_stays_when_a_step_of_going_back_fails(upgraded, flags):
    upgraded.install(B, cut="KILL:enable cpc-web")
    done = upgraded.install(B, **flags)
    assert done.returncode == 1 and "끝까지 되돌리지 못했다" in done.stderr and "443으로 응답한다" not in done.stderr
    assert upgraded.pending.is_symlink()
    upgraded.install(B, badenv="1")
    assert upgraded.is_settled_on(A)


@pytest.mark.parametrize("flags", [{"nosystemd": "1"}, {"fail": "disable cpc-web"}, {"fail": "reload-or-restart caddy"}])
def test_the_mark_stays_when_a_first_install_is_not_really_closed(server, flags):
    server.install(A, cut="KILL:enable cpc-web")
    done = server.install(A, **flags)
    assert done.returncode == 1 and "멈춰 두었다" not in done.stderr
    assert server.pending.is_symlink()
    server.install(A, badenv="1")
    assert server.is_closed()


def test_a_broken_previous_release_does_not_block_a_new_install(upgraded):
    """직전 판이 뜨지 않아도 되돌릴 대상은 그 판이다. 여기서 막으면 고친 판도 설치할 수 없다."""
    upgraded.install(B, cut="KILL:start cpc-web")
    done = upgraded.install(B, bad=A)
    assert done.returncode == 0 and "응답하지 않는다" in done.stderr
    assert upgraded.is_settled_on(B)


def test_an_install_is_not_finished_until_the_public_address_answers(upgraded):
    assert upgraded.install(B, noTLS=B).returncode == 1
    assert upgraded.is_settled_on(A)


def test_a_first_install_without_a_certificate_is_closed(server):
    assert server.install(A, noTLS=A).returncode == 1
    assert server.is_closed()


def test_a_link_that_could_not_go_back_does_not_start_on_boot(upgraded):
    upgraded.install(B, cut="KILL:enable cpc-web")                # 끝나기 직전이라 자동 시작이 켜져 있다
    assert upgraded.starts_on_boot()
    folder = upgraded.current.parent
    folder.chmod(0o555)
    try:
        done = upgraded.install(B)
        if os.access(folder, os.W_OK):
            pytest.skip("root에게는 쓰기 금지가 통하지 않는다")
    finally:
        folder.chmod(0o755)
    assert done.returncode == 1 and upgraded.current.readlink().name == B
    assert not upgraded.starts_on_boot() and upgraded.pending.is_symlink()


@pytest.mark.parametrize("address", [f"https://{DOMAIN}/api/health", "http://127.0.0.1:8000/api/health"])
def test_a_reply_that_was_cut_off_is_not_an_answer(upgraded, address):
    assert upgraded.install(B, cutoff=address).returncode == 1
    assert upgraded.current.readlink().name == A


def test_waiting_for_the_public_address_has_one_deadline(upgraded):
    """요청마다 제한 시간을 다 써도 기다린 시간의 합은 정한 값을 넘지 않는다. 시험에서는 120초를 3초로 줄인다."""
    script = upgraded.script.read_text(encoding="utf-8")
    assert script.count("wait_public 120 ") == 1
    upgraded.script.write_text(script.replace("wait_public 120 ", "wait_public 3 ").replace("wait_public 10;", "false;"), encoding="utf-8")
    assert upgraded.install(B, hang="1").returncode == 1
    waited = [int(line) for line in (upgraded.state / "waited").read_text().split()]
    assert 0 < sum(waited) <= 3


def test_a_mark_without_its_record_stops_the_install(upgraded):
    upgraded.install(B, cut="KILL:start cpc-web")
    (upgraded.pending / "previous").unlink()
    done = upgraded.install(A)
    assert done.returncode == 1 and "기록을 읽지 못했다" in done.stderr
    assert upgraded.pending.is_symlink()


def test_a_link_that_was_never_a_service_is_not_gone_back_to(server):
    server.current.symlink_to(server.root / "opt/cpc/releases" / B)
    assert server.install(A, bad=A).returncode == 1
    assert server.is_closed()
