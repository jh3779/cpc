#!/usr/bin/env python3
"""커밋 메시지 검사(lefthook commit-msg). 첫 줄 필수·72자 이하·WIP 금지. 병합·되돌리기·fixup 메시지는 통과."""
import sys

msg = open(sys.argv[1], encoding="utf-8").read()
lines = [l for l in msg.splitlines() if not l.startswith("#")]
first = lines[0].strip() if lines else ""
if first.startswith(("Merge ", "Revert ", "fixup!", "squash!")):
    sys.exit(0)
errors = []
if not first:
    errors.append("첫 줄(무엇을 바꿨는지)이 비어 있습니다.")
if len(first) > 72:
    errors.append(f"첫 줄이 {len(first)}자입니다(72자 이하). 자세한 설명은 빈 줄 뒤 본문에 쓰세요.")
if first.upper().startswith(("WIP", "TMP", "TEMP")):
    errors.append("WIP·임시 커밋은 올리지 않습니다. 정리한 뒤 커밋하세요(PR은 Squash 병합이라 PR 제목이 최종 메시지가 됩니다).")
if errors:
    print("커밋 메시지 규칙 위반:\n  - " + "\n  - ".join(errors) + "\n(규칙: CONTRIBUTING.md '커밋 메시지')")
    sys.exit(1)
