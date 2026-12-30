#!/usr/bin/env bash
# 배포 뒤 확인(서버에서 root로). 점검표 A-1~A-3·A-8·A-9와 B-3을 실제 경로(443)로 본다. 읽기와 가짜 콜백 1회만 한다.
# 사용: sudo bash check.sh <도메인>
set -uo pipefail
[ $# -eq 1 ] && [ "$(id -u)" = 0 ] || { echo "사용: sudo bash check.sh <도메인>" >&2; exit 2; }
domain=$1 log=/var/log/caddy/cpc-access.log bad=0
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
ok() { echo "합격  $1"; }
no() { echo "불합격 $1"; bad=1; }
same() { if [ "$2" = "$3" ]; then ok "$1"; else no "$1 — 나온 값 $2, 맞는 값 $3"; fi; }
web() { curl -s -o "$tmp/body" -w '%{http_code}' --max-time 10 --resolve "$domain:443:127.0.0.1" --resolve "$domain:80:127.0.0.1" "$@"; }

same "A-1 건강 확인(https, 인증서 검증 포함)" "$(web "https://$domain/api/health")" 200
code=$(web "http://$domain/")
case "$code" in 301|308) ok "A-2 http는 https로 넘어감" ;; *) no "A-2 http 응답 $code" ;; esac
same "화면이 열림" "$(web "https://$domain/")" 200
if grep -q '<div id="root">' "$tmp/body"; then ok "화면 파일이 CPC 화면임"; else no "화면 파일 내용이 다름"; fi
same "A-3 로그인 전에는 막힘" "$(web "https://$domain/api/backend")" 401
same "A-8 다른 Host 거부" "$(curl -s -o /dev/null -w '%{http_code}' -H 'Host: other.invalid' http://127.0.0.1:8000/api/health)" 403
same "A-8 Origin 없는 POST 거부" "$(web -X POST -d '' "https://$domain/api/auth/logout")" 403

ss -Hltn 'sport = :8000' > "$tmp/listen"
if [ -s "$tmp/listen" ] && ! grep -qv '127\.0\.0\.1:8000' "$tmp/listen"; then ok "8000은 서버 안에서만 들음"; else no "8000이 밖에 열렸거나 듣고 있지 않음"; fi
same "DB 파일 권한" "$(stat -c %a /var/lib/cpc/web.db 2>/dev/null)" 600

# B-3: 가짜 로그인 콜백을 실제 경로로 한 번 보내고, 표식이 어느 로그에도 없는지 본다
mark="B3CHECK$(date +%s)$RANDOM" since="@$(($(date +%s) - 1))"
if before=$(wc -l < "$log") 2>/dev/null; then
  same "B-3 콜백이 앱까지 닿음" "$(web "https://$domain/api/auth/callback?code=$mark&state=$mark")" 302
  sleep 2
  if tail -n "+$((before + 1))" "$log" > "$tmp/access" && journalctl --no-pager -u cpc-web -u caddy --since "$since" > "$tmp/journal"; then
    same "B-3 프록시 로그에 콜백 1줄" "$(grep -c '/api/auth/callback' "$tmp/access")" 1
    cat "$tmp/access" "$tmp/journal" > "$tmp/new"
    same "B-3 표식이 남은 로그 줄" "$(grep -c "$mark" "$tmp/new")" 0
  else no "B-3 로그를 읽지 못함"; fi
else no "B-3 프록시 로그가 없거나 읽지 못함"; fi
if journalctl --no-pager -u cpc-web -u caddy > "$tmp/journal" && [ -s "$tmp/journal" ] && cat "$log" "$tmp/journal" > "$tmp/all"; then
  same "A-9 로그 전체의 비밀값 흔적" "$(grep -cE '[?&](code|state)=|client_secret|access_token|sg_session=' "$tmp/all")" 0
else no "A-9 로그를 읽지 못함"; fi

if [ "$bad" = 0 ]; then
  echo "자동 확인은 모두 합격이다. 사람이 볼 것: A-4 로그인 · A-5 허용 밖 계정 거부 · A-6 큰 흐름 · A-7 재시작 · A-10 사용량 · A-11 정리 승인 거부"
else
  echo "불합격이 있다. 밖에 알리기 전에 고친다."; exit 1
fi
