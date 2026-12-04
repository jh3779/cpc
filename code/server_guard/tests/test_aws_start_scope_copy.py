"""실제 배포 모드(aws-start) 화면이 **실제 범위**를 말하는지 — 2026-12-04 소유자 지시 「A1, A2 진행」(조사 보고서 2절).

A1: 실제 배포 모드에서는 고정 예시 「팀 테스트 · 7일 · $10」·「배포 전에 팀원 접속부터 확인해요」·「팀원 접속 방식: 확인 필요」 대신
    실제 범위(서버 1대 · 만든 뒤 50분 자동 삭제 · 들어오는 연결 없음)를 보여 준다(D-091 ①·③, 인바운드 0).
A2: 코드가 금액을 계산하지 않는데(D-091 ①) 「예상 요금을 확인했어요」를 받지 않는다 — 실제 배포 모드에서는 「범위(상한)를 확인했어요」로,
    「실제 예상 요금: 미산정」 칸은 「상한: 서버 1대 · 50분」으로.
다른 모드(mock·engine)의 문구는 바꾸지 않는다. 화면 문구의 숫자는 서버 상수(`AUTO_TEARDOWN_AFTER`·`SELF_TERMINATE_MINUTES`)와 대조한다."""
from __future__ import annotations

import pathlib
import re

REPO = pathlib.Path(__file__).resolve().parents[3]
FRONT = REPO / "frontend" / "src"


def _read(rel: str) -> str:
    return (FRONT / rel).read_text(encoding="utf-8")


def _scope() -> dict[str, str]:
    text = _read("lib/awsStartScope.ts")
    return dict(re.findall(r"^  (\w+): '([^']*)',?$", text, re.M))


def test_scope_text_matches_the_server_constants():
    import ast
    src = (REPO / "code/server_guard/src/server_guard/web_backend.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    values = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            values[node.targets[0].id] = node.value
    terminate = values["SELF_TERMINATE_MINUTES"].value
    teardown = values["AUTO_TEARDOWN_AFTER"].keywords[0].value.value          # timedelta(minutes=N)
    assert terminate == teardown == 50
    scope = _scope()
    for key in ("chip", "cost", "confirm"):
        assert f"{teardown}분" in scope[key], key
    assert "서버 1대" in scope["chip"] and "외부 접속 없음" in scope["chip"]
    assert "계산하지 않아요" in scope["confirm"] and "계산하지 않아요" in scope["costNote"]
    assert not re.search(r"\$\d", " ".join(scope.values()))                    # 금액을 지어내지 않는다


def test_deploy_page_uses_the_real_scope_only_in_aws_start_mode():
    page = _read("pages/Deploy/DeployPage.tsx")
    assert "import { AWS_START_SCOPE } from '../../lib/awsStartScope'" in page
    # A1: 제목·접속 칸은 실제 배포 모드에서 실제 범위로(다른 모드는 예전 문구 그대로)
    assert re.search(r"backend\.mode === 'aws-start'\s*\?\s*AWS_START_SCOPE\.title\s*:\s*'배포 전에 팀원 접속부터 확인해요'", page)
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.accessLabel : '팀원 접속 방식'", page)
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.access : '확인 필요'", page)
    # A2: 요금 칸·확인란·남은 것
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.costLabel : '실제 예상 요금'", page)
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.cost : '미산정'", page)
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.confirm : '예상 요금을 확인했어요'", page)
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.confirmDone : '✓ 예상 요금 확인\(승인 때 확인됨\)'", page)
    assert re.search(r"!feeConfirmed && \(isAwsStart \? AWS_START_SCOPE\.missing : '예상 요금 확인'\)", page)
    # 실제 배포 모드 안내 문장에서도 「예상 요금 확인」을 말하지 않는다
    aws_copy = page[page.index("if (backend.mode === 'aws-start') {"):page.index("if (backend.mode === 'engine') {")]
    assert "예상 요금" not in aws_copy and "범위" in aws_copy


def test_project_start_shows_the_real_scope_in_aws_start_mode():
    page = _read("pages/ProjectStart/ProjectStartPage.tsx")
    assert "import { AWS_START_SCOPE } from '../../lib/awsStartScope'" in page
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.chip : '팀 테스트 · 7일 · \$10'", page)
    goal = page[page.index("function GoalConfirmation("):page.index("export default function ProjectStartPage")]
    assert "AWS_START_SCOPE.goalNote" in goal and "isAwsStart" in goal
