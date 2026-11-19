#!/usr/bin/env bash
# 커밋 전에 스테이징된 변경을 비밀값 검사하는 pre-commit 훅을 설치한다(로컬 .git/hooks, 저장소에 올라가지 않음).
set -eu
cd "$(git rev-parse --show-toplevel)"
cat > .git/hooks/pre-commit <<'HOOK'
#!/usr/bin/env bash
exec bash "$(git rev-parse --show-toplevel)/scripts/check_secrets.sh" --staged
HOOK
chmod +x .git/hooks/pre-commit
echo "pre-commit 훅 설치 완료: 커밋 전에 scripts/check_secrets.sh --staged 실행"
