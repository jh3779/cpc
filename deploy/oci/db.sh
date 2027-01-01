#!/usr/bin/env bash
# 웹 DB(SQLite)의 기록을 공용 DB(MySQL)로 옮기고 확인한다(서버에서 root로). 지금 설치된 판의 명령을 서비스와 같은 계정·환경 파일로 돌린다.
# 사용: sudo bash /opt/cpc/current/deploy/db.sh check|move|compare|add-plans|add-records
#   check: 옮기지 않은 것이 남았는지 읽기만 한다(서비스가 떠 있어도 된다). 나머지는 서비스를 멈춘 뒤에만 한다.
# 순서와 결과를 읽는 법은 README.md 5절에 있다.
set -euo pipefail
die() { echo "멈춤: $*" >&2; exit 1; }

[ $# -eq 1 ] || die "사용: db.sh check|move|compare|add-plans|add-records"
case "$1" in
  move) flag=() ;;                        # 빈 공용 DB에 표를 만들고 전부 옮긴다
  check|compare|add-plans|add-records) flag=("--$1") ;;
  *) die "모르는 일이다: $1" ;;
esac
[ "$(id -u)" = 0 ] || die "root로 실행한다"
env_file=/etc/cpc/web.env db=/var/lib/cpc/web.db current=/opt/cpc/current
[ -f "$db" ] || die "$db 가 없다"

# 설치와 겹치지 않게 한다 — 설치가 도중에 서비스를 다시 켠다
exec 9>/run/cpc-install.lock
flock -n 9 || die "설치나 다른 이전이 진행 중이다"
if [ "$1" != check ]; then
  case "$(systemctl show -p ActiveState --value cpc-web)" in
    inactive|failed) ;;
    *) die "서비스가 떠 있다 — sudo systemctl stop cpc-web 뒤에 다시 한다" ;;
  esac
fi
systemd-run --quiet --wait --collect --pipe -p User=cpc -p PrivateTmp=yes -p EnvironmentFile="$env_file" \
  -p WorkingDirectory="$current/code/server_guard" -p Environment="PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1" \
  "$current/venv/bin/python" -m server_guard.db_migrate --web "$db" ${flag[@]+"${flag[@]}"}
