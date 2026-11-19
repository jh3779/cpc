#!/usr/bin/env bash
# 로컬 브랜치 규칙 검사(lefthook pre-commit). main에서 직접 커밋하지 않고, 브랜치 이름이 규칙을 따르는지 본다.
# 규칙: <종류>/<영문-소문자-하이픈>, 종류 = docs research feat fix chore decision  (docs/collaboration/branching.md)
# 건너뛰기(권장하지 않음): SKIP_BRANCH_CHECK=1 git commit ...
[ "${SKIP_BRANCH_CHECK:-}" = "1" ] && exit 0
b=$(git symbolic-ref --short -q HEAD || true)
[ -z "$b" ] && exit 0                       # 리베이스·분리된 HEAD 상태는 검사하지 않는다
if [ "$b" = "main" ]; then
  echo "main에는 직접 커밋하지 않습니다(GitHub에서도 push가 거부됩니다)."
  echo "  → git switch -c docs/짧은-설명   으로 브랜치를 만든 뒤 커밋하세요."
  exit 1
fi
if ! echo "$b" | grep -Eq '^(docs|research|feat|fix|chore|decision)/[a-z0-9][a-z0-9._-]*$'; then
  echo "브랜치 이름 '$b' 이(가) 규칙에 맞지 않습니다: <docs|research|feat|fix|chore|decision>/<영문-소문자-하이픈>"
  echo "  → git branch -m <새-이름>"
  exit 1
fi
exit 0
