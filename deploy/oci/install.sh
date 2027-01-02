#!/usr/bin/env bash
# 서버에 설치·교체한다(서버에서 root로). 되돌릴 때는 직전 묶음으로 같은 명령을 다시 실행한다.
# 사용: sudo bash install.sh <cpc-….tar.gz> <도메인>
# 새 판이 뜨지 않거나 로그인이 꺼져 있거나 도중에 끊기면(SSH 끊김, Ctrl-C) 직전 판으로 되돌리고 실패로 끝난다.
# 되돌릴 틈도 없이 끊겼으면(강제 종료, 재부팅) 다음 실행이 먼저 되돌린 뒤 설치한다.
# 공용 DB로 켤 때 옮기지 않은 작업 기록이 남았으면 서비스를 멈추기 전에 끝난다. 화면에서 보이지 않아도 되면 앞에 CPC_LEAVE_RECORDS=1을 붙인다.
set -euo pipefail
die() { echo "멈춤: $*" >&2; exit 1; }

[ $# -eq 2 ] || die "사용: install.sh <묶음> <도메인>"
[ "$(id -u)" = 0 ] || die "root로 실행한다"
pkg=$(readlink -f "$1") domain=$2
python=${CPC_PYTHON:-python3.12}
env_file=/etc/cpc/web.env unit=/etc/systemd/system/cpc-web.service caddyfile=/etc/caddy/Caddyfile
db=/var/lib/cpc/web.db                  # 서비스가 쓸 수 있는 곳은 /var/lib/cpc뿐이다
[[ "$domain" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?\.[a-z]{2,}$ ]] || die "도메인은 소문자 이름만(https://·경로·포트 없이)"
for c in "$python" caddy curl flock runuser sha256sum systemctl systemd-run; do command -v "$c" >/dev/null || die "$c 명령이 없다"; done
id caddy >/dev/null 2>&1 || die "caddy 계정이 없다(Caddy를 패키지로 설치하면 생긴다)"

# reply <초> <curl 인자> — 응답을 끝까지 받았을 때만 그 상태 코드를, 아니면 000을 낸다
reply() { local limit=$1 got; shift; got=$(curl -s -o /dev/null -w '%{http_code}' --max-time "$limit" "$@") && echo "$got" || echo 000; }
# wait_200 <초> <curl 인자> — 200이 올 때까지 다시 묻는다. 요청에 걸린 시간까지 합쳐 정한 초를 넘기지 않는다
wait_200() {
  local seconds=$1 end=$((SECONDS + $1)) left; shift
  for _ in $(seq "$seconds"); do
    left=$((end - SECONDS)); [ "$left" -gt 0 ] || return 1
    code=$(reply "$((left < 5 ? left : 5))" "$@")
    [ "$code" != 200 ] || return 0
    sleep 1
  done
  return 1
}
wait_healthy() { wait_200 30 -H "Host: $domain" http://127.0.0.1:8000/api/health; }
wait_public() { wait_200 "$1" --resolve "$domain:443:127.0.0.1" "https://$domain/api/health"; }    # 밖에서 들어오는 경로(인증서 검증 포함)
# 바꾸는 동안에만 있는 표시. 이번에 남긴 사본 폴더를 가리키고, 그 안의 previous에 되돌릴 판이 적혀 있다(첫 설치면 비어 있다)
pending=/opt/cpc/installing
# $previous와 $backup대로 되돌린다. 끝까지 되돌렸을 때만 표시를 지운다.
# 환경 파일은 되돌리지 않는다 — 옛 허용 목록을 되살리면 차단한 계정이 다시 들어온다. 그 설정으로 뜨지 않으면 닫힌 채로 둔다.
restore() {
  local ok=1
  trap - ERR
  trap '' HUP INT TERM PIPE               # 되돌리는 도중에는 끊겨도 끝까지 간다
  set +e                                  # 한 단계가 실패해도 나머지 복구를 계속한다
  systemctl stop cpc-web
  # 멈춘 것을 확인하지 못하면 확인하지 않은 판이 떠 있다고 본다
  case "$(systemctl show -p ActiveState --value cpc-web)" in inactive|failed) ;; *) ok=0 ;; esac
  if [ -f "$unit" ]; then systemctl disable cpc-web || ok=0; fi    # 되돌리지 못한 채 재부팅돼도 저절로 뜨지 않게
  if [ -n "$previous" ]; then
    ln -sfn "$previous" /opt/cpc/current || ok=0
    cp -p "$backup/cpc-web.service" "$unit" || ok=0
    systemctl daemon-reload || ok=0
    systemctl reset-failed cpc-web         # 새 판이 다 쓴 시작 횟수를 비운다
    # 시작 결과는 ok에 넣지 않는다 — 직전 판이 뜨지 않아도 되돌릴 대상은 그 판이고, 여기서 막으면 고친 판도 설치할 수 없다
    if [ "$ok" = 1 ]; then systemctl enable cpc-web || ok=0; systemctl start cpc-web; fi
  else
    rm -f /opt/cpc/current || ok=0
  fi
  if [ -f "$backup/Caddyfile" ]; then
    cp -p "$backup/Caddyfile" "$caddyfile" && systemctl reload-or-restart caddy || ok=0    # 멈춰 있으면 시작한다
  else
    rm -f "$caddyfile" && systemctl stop caddy || ok=0
  fi
  if [ "$ok" = 0 ]; then :
  elif [ -z "$previous" ]; then echo "직전 판이 없어 서비스를 멈춰 두었다" >&2
  elif wait_healthy && wait_public 10; then echo "직전 판으로 되돌렸고 443으로 응답한다: $previous" >&2
  else echo "직전 판으로 되돌렸지만 응답하지 않는다 — 직접 확인한다: systemctl status cpc-web caddy" >&2
  fi
  if [ "$ok" = 1 ]; then rm -f "$pending" || ok=0; fi
  echo "로그: journalctl -u cpc-web -n 50 · 바꾸기 전 사본: $backup" >&2
  set -e
  [ "$ok" = 1 ] || { echo "끝까지 되돌리지 못했다 — systemctl status cpc-web caddy를 보고 원인을 고친 뒤 다시 실행하면 처음부터 다시 되돌린다" >&2; return 1; }
}
rollback() {
  trap '' HUP INT TERM PIPE
  echo "새 판에 문제가 있거나 도중에 끊겨 되돌린다" >&2 || true
  restore || true
  exit 1
}

# 서버에서 설치는 한 번에 하나만. 스크립트가 끝나면 풀린다
exec 9>/run/cpc-install.lock
flock -n 9 || die "다른 설치가 진행 중이다"

# 0. 지난 설치가 도중에 끊겼으면 먼저 되돌린다 — 확인을 마치지 않은 판이 되돌릴 대상이 되지 않게
if [ -L "$pending" ]; then
  backup=$(readlink "$pending")
  previous=$(cat "$backup/previous") || die "끊긴 설치의 기록을 읽지 못했다: $backup"
  echo "지난 설치가 도중에 끊겨 먼저 되돌린다" >&2
  restore || exit 1
  trap - HUP INT TERM PIPE
fi

# 1. 설정 확인 — 값은 화면에 내지 않는다
[ -f "$env_file" ] || die "$env_file 이 없다(web.env.example을 복사해 채운다)"
[ "$(stat -c '%u %a' "$env_file")" = "0 600" ] || die "$env_file 은 소유자 root, 권한 0600이어야 한다"
value() { sed -n "s/^$1=//p" "$env_file" | tail -n 1; }
for n in WEB_AUTH WEB_PUBLIC_URL GITHUB_CLIENT_ID GITHUB_CLIENT_SECRET ALLOWED_GITHUB_IDS WEB_DB; do
  [ -n "$(value "SERVER_GUARD_$n")" ] || die "$env_file 의 SERVER_GUARD_$n 이 비어 있다"
done
[ "$(value SERVER_GUARD_WEB_AUTH)" = github ] || die "SERVER_GUARD_WEB_AUTH는 github여야 한다"
[ "$(value SERVER_GUARD_WEB_PUBLIC_URL)" = "https://$domain" ] || die "SERVER_GUARD_WEB_PUBLIC_URL이 https://$domain 과 다르다"
[ "$(value SERVER_GUARD_WEB_DB)" = "$db" ] || die "SERVER_GUARD_WEB_DB는 $db 여야 한다"
if [ -e "$db" ]; then
  [ -f "$db" ] && runuser -u cpc -- test -r "$db" -a -w "$db" || die "$db 가 파일이 아니거나 cpc 계정이 쓸 수 없다"
fi
if grep -qE '^[[:space:]]*(export[[:space:]]+)?AWS_' "$env_file"; then die "$env_file 에 AWS_ 로 시작하는 값이 있다 — 공개 서버에는 두지 않는다"; fi

# 2. 묶음 확인과 풀기
(cd "$(dirname "$pkg")" && sha256sum -c --quiet "$(basename "$pkg").sha256") || die "묶음의 해시가 다르거나 .sha256 파일이 없다"
sha=$(tar -xzOf "$pkg" ./RELEASE)
[[ "$sha" =~ ^[0-9a-f]{40}$ ]] || die "묶음의 커밋 표시가 올바르지 않다"
id cpc >/dev/null 2>&1 || useradd --system --no-create-home --home-dir /var/lib/cpc --shell /usr/sbin/nologin cpc
release=/opt/cpc/releases/$sha
if [ ! -f "$release/.ready" ]; then
  rm -rf "$release"                       # 설치하다 멈춘 이 커밋의 폴더만
  install -d -m 0755 /opt/cpc /opt/cpc/releases "$release"
  tar -xzf "$pkg" -C "$release" --no-same-owner
  (cd "$release" && sha256sum -c --quiet SHA256SUMS) || die "푼 파일의 해시가 다르다"
  "$python" -m venv "$release/venv"
  "$release/venv/bin/python" -m pip install --quiet --disable-pip-version-check --only-binary :all: --require-hashes \
    -r "$release/code/server_guard/requirements-web.txt" || die "패키지를 설치하지 못했다(서비스는 그대로 둔다)"
  chmod -R a+rX,go-w "$release"
  touch "$release/.ready"
fi
# 서비스가 받을 환경 그대로(systemd가 파일을 읽는다) 새 판을 불러와 본다 — 빠진 패키지와 틀린 설정을 서비스를 멈추기 전에 찾는다.
# 위의 확인은 글자로만 본 것이라, 서비스가 실제로 받는 값도 여기서 다시 본다. 그다음 DB만 임시 파일로 바꿔 운영 DB는 건드리지 않는다.
# 공용 DB(SERVER_GUARD_DB)는 내용을 바꾸지 않는다: 로그인과 기록의 쓰기 권한이 있는지 행을 바꾸지 않고 보고, 웹 DB에 옮기지 않은 것이 남았는지 읽는다.
systemd-run --quiet --wait --collect --pipe -p User=cpc -p PrivateTmp=yes -p ProtectHome=yes -p EnvironmentFile="$env_file" \
  -p WorkingDirectory="$release/code/server_guard" -p Environment="PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1" \
  "$release/venv/bin/python" -c 'import os, sys, tempfile
if os.environ.get("SERVER_GUARD_WEB_DB") != sys.argv[1]:
    sys.exit("서비스가 받는 SERVER_GUARD_WEB_DB가 정해진 경로와 다르다(같은 이름이 두 번 있는지 본다)")
if any(name.startswith("AWS_") for name in os.environ):
    sys.exit("서비스가 AWS_ 로 시작하는 값을 받는다")
os.environ["SERVER_GUARD_WEB_DB"] = tempfile.mkdtemp() + "/check.db"
# 앱은 불러오는 것만으로 공용 DB의 행을 지울 수 있어(끝난 과정의 가입 시도 등) 주소를 빼고 불러온다. 공용 DB는 아래에서 따로 본다
shared = os.environ.pop("SERVER_GUARD_DB", "").strip()
from server_guard import api
if not api.AUTH.enabled or api.AUTH.public_origin != sys.argv[2]:
    sys.exit("로그인이 꺼져 있거나 공개 주소가 도메인과 다르다")
# 기관 연결 등록은 공용 DB가 있을 때만 설정 파일을 읽으므로, 주소를 뺀 위의 불러오기로는 틀린 파일을 찾지 못한다
broker = os.environ.get("SERVER_GUARD_BROKER_IDENTITY", "").strip()
if shared and broker:
    try:
        from server_guard import broker_sts
        broker_sts.load_broker_identity(broker)
    except Exception as error:
        sys.exit(f"SERVER_GUARD_BROKER_IDENTITY의 설정 파일을 읽지 못했다({type(error).__name__})")
if shared:
    from server_guard.db import Database
    class Undo(Exception):
        pass
    try:
        with Database(shared).transaction() as tx:
            # 로그인과 기록이 쓰는 표마다 넣기·고치기·지우기 권한을 0행짜리 문장으로 본다. 행은 생기지도 바뀌지도 않는다
            for table, column in (("users", "login"), ("oauth_states", "expires_at"), ("sessions", "expires_at"), ("plan_owners", "created_at"),
                                  ("history", "status"), ("ops_watches", "state"), ("ops_notices", "status"), ("ops_history", "sha")):
                tx.execute(f"INSERT INTO {table} SELECT * FROM {table} WHERE 1 = 0")
                tx.execute(f"UPDATE {table} SET {column} = {column} WHERE 1 = 0")
                tx.execute(f"DELETE FROM {table} WHERE 1 = 0")
            # 로그인과 그 뒤 첫 요청이 쓰는 칸은 실제로 넣고 고쳐 본다(GitHub 번호는 양수라 -1은 겹치지 않는다)
            past = "1970-01-01T00:00:00+00:00"
            tx.insert("users", github_id=-1, login="install-preflight", first_seen=past, last_seen=past, revoke_epoch=0, link_version=0)
            tx.execute("UPDATE users SET login = login, first_seen = first_seen, last_seen = last_seen WHERE github_id = ?", (-1,))
            tx.insert("sessions", token_hash="install-preflight", github_id=-1, expires_at=past, issued_at=past, last_seen_at=past, revoke_epoch=0)
            tx.execute("UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?", (past, "install-preflight"))
            raise Undo      # 항상 되돌린다
    except Undo:
        pass
    except Exception as error:
        sys.exit(f"공용 DB에 쓰지 못했다({type(error).__name__}) — 계정의 권한을 본다")
if shared and os.path.exists(sys.argv[1]):
    from server_guard.db import Database
    from server_guard.db_migrate import not_moved
    try:
        left = not_moved(Database(shared, read_only=True), sys.argv[1])
    except Exception as error:
        sys.exit(f"웹 DB와 공용 DB를 비교하지 못했다({type(error).__name__})")
    if left["plan_owners"] or (any(left.values()) and sys.argv[3] != "1"):
        sys.exit(f"공용 DB로 옮기지 않은 것이 남았다: {left} — deploy/oci/README.md 5절")' "$db" "https://$domain" "${CPC_LEAVE_RECORDS:-}" \
  || die "이 환경 파일로는 새 판이 뜨지 않는다(서비스는 그대로 둔다)"
install -d -m 0755 /etc/caddy
sed "s/__DOMAIN__/$domain/" "$release/deploy/Caddyfile.template" > "$caddyfile.new"
chmod 0644 "$caddyfile.new"
# root로 검사하면 로그 파일이 root 소유로 생겨 Caddy가 쓰지 못한다
runuser -u caddy -- caddy validate --adapter caddyfile --config "$caddyfile.new" || die "Caddy 설정이 올바르지 않다(서비스는 그대로 둔다)"

# 3. 멈추고 백업한 뒤 바꾼다
previous=$(readlink /opt/cpc/current || true)
[ -f "$unit" ] || previous=""            # 서비스로 등록된 적이 없으면 되돌릴 판이 아니다
backup=/var/backups/cpc/$(date -u +%Y%m%dT%H%M%SZ)-$$
install -d -m 0700 /var/backups/cpc "$backup"
if [ -f "$unit" ]; then cp -p "$unit" "$backup/"; fi
if [ -f "$caddyfile" ]; then cp -p "$caddyfile" "$backup/"; fi
printf '%s' "$previous" > "$backup/previous"
sync                                     # 전원이 나가도 표시가 가리키는 사본이 먼저 남아 있게
ln -s "$backup" "$pending"
trap rollback ERR HUP INT TERM PIPE
sync
# 확인을 마칠 때까지 자동 시작을 끈다 — 이 사이에 재부팅되면 확인하지 않은 판이 뜨지 않고 멈춘 채로 있다
if [ -n "$previous" ]; then systemctl disable cpc-web; systemctl stop cpc-web; fi
if [ -d /var/lib/cpc ]; then cp -a /var/lib/cpc "$backup/state"; fi
ln -sfn "$release" /opt/cpc/current
install -m 0644 "$release/deploy/cpc-web.service" "$unit"
systemctl daemon-reload
systemctl reset-failed cpc-web || true
systemctl start cpc-web

wait_healthy || { echo "건강 확인 응답: $code" >&2; rollback; }
code=$(reply 5 -H "Host: $domain" http://127.0.0.1:8000/api/backend)
[ "$code" = 401 ] || { echo "로그인 없이 /api/backend가 $code 다(401이어야 한다)" >&2; rollback; }
# 로그인 시작은 DB에 쓴다. 여기서 실패하면 아무도 로그인할 수 없다
code=$(reply 5 -H "Host: $domain" http://127.0.0.1:8000/api/auth/login)
[ "$code" = 302 ] || { echo "로그인 시작이 $code 다(302여야 한다)" >&2; rollback; }

# 4. API가 정상일 때만 밖으로 연다
mv "$caddyfile.new" "$caddyfile"
systemctl enable caddy
systemctl reload-or-restart caddy        # 떠 있으면 다시 읽기만 해서, 실패해도 옛 설정으로 계속 연다
wait_public 120 || { echo "https://$domain 이 응답하지 않는다 — 도메인·80·443·인증서를 본다: journalctl -u caddy -n 50" >&2; rollback; }    # 첫 설치는 인증서를 받는 동안 기다린다
systemctl enable cpc-web                 # 모두 확인한 판만 재부팅 때 저절로 뜬다
trap '' HUP INT TERM PIPE
rm -f "$pending"                         # 여기까지 와야 끝난 설치다
trap - ERR
echo "설치했다: $sha"
echo "다음: sudo bash /opt/cpc/current/deploy/check.sh $domain"
