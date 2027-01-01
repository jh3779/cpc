#!/usr/bin/env bash
# 배포 묶음 만들기(개발 컴퓨터에서). 커밋에 있는 파일만 쓰고, 작업 중인 변경은 넣지 않는다.
# 사용: bash deploy/oci/package.sh <커밋> <저장소 밖 출력 폴더> [--rehearsal]
#   --rehearsal: origin/main에 없는 커밋도 받는다(연습용. 서버에는 올리지 않는다)
set -euo pipefail
die() { echo "멈춤: $*" >&2; exit 1; }

[ $# -ge 2 ] || die "사용: package.sh <커밋> <출력 폴더> [--rehearsal]"
repo=$(cd "$(dirname "$0")/../.." && pwd)
sha=$(git -C "$repo" rev-parse --verify "$1^{commit}") || die "커밋을 찾지 못했다: $1"
mkdir -p "$2"
out=$(cd "$2" && pwd)
case "$out/" in "$repo"/*) die "출력 폴더는 저장소 밖이어야 한다" ;; esac
if [ "${3:-}" != --rehearsal ]; then
  git -C "$repo" merge-base --is-ancestor "$sha" origin/main || die "origin/main에 없는 커밋이다(git fetch 뒤 다시 확인)"
fi

# 앱이 실행 중에 읽는 것 전부. 저장소와 같은 자리에 두어야 템플릿 생성기와 정책 파일을 찾는다.
runtime=(code/server_guard/src code/server_guard/scripts code/server_guard/data code/server_guard/requirements-web.txt
  docs/02_technical-design/policies)

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/src" "$work/cpc"
git -C "$repo" archive "$sha" "${runtime[@]}" deploy/oci frontend | tar -x -C "$work/src"

# 화면은 시험까지 통과한 그 실행의 결과만 담는다. API 주소는 비워 같은 주소의 /api를 부르게 한다.
(cd "$work/src/frontend" && unset VITE_API_BASE_URL && npm ci --no-audit --no-fund && npm test && npm run build)
[ -s "$work/src/frontend/dist/index.html" ] || die "dist/index.html이 없다"

cp -R "$work/src/code" "$work/src/docs" "$work/cpc/"
cp -R "$work/src/deploy/oci" "$work/cpc/deploy"
cp -R "$work/src/frontend/dist" "$work/cpc/dist"
echo "$sha" > "$work/cpc/RELEASE"
(cd "$work/cpc" && find . -type f ! -name SHA256SUMS -print0 | LC_ALL=C sort -z | xargs -0 shasum -a 256 > SHA256SUMS)

name="cpc-${sha:0:12}.tar.gz"
COPYFILE_DISABLE=1 tar -czf "$out/$name" -C "$work/cpc" .
(cd "$out" && shasum -a 256 "$name" > "$name.sha256")
echo "커밋 $sha"
echo "묶음 $out/$name"
cat "$out/$name.sha256"
