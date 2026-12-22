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
    # #245 리뷰: 서버 수·시간은 「사용 범위」이고, 금액 상한은 D-091이 정한 $5 하나뿐이다(코드는 계산·강제하지 않는다)
    assert "요금" not in scope["costLabel"] and "범위" in scope["costLabel"]
    d091 = next(l for l in (REPO / "docs/01_canonical/결정-기록.md").read_text(encoding="utf-8").splitlines() if l.startswith("| D-091 |"))
    cap = re.search(r"금액 상한 \*\*(\$\d+)\*\*", d091).group(1)
    amounts = {k: re.findall(r"\$\d+", v) for k, v in scope.items()}
    assert {k for k, v in amounts.items() if v} == {"budget", "budgetValue", "confirm"}       # 금액은 승인된 상한에만
    assert all(a == [cap] for a in amounts.values() if a)
    for key in ("budget", "confirm"):
        assert "계산" in scope[key] and "강제하지 않" in scope[key], key


def test_deploy_page_uses_the_real_scope_only_in_aws_start_mode():
    page = _read("legacy/pages/Deploy/DeployPage.tsx")
    assert re.search(r"import \{ (AWS_START_FEE_CARDS, )?AWS_START_SCOPE \} from '\.\./\.\./\.\./lib/awsStartScope'", page)
    # A1: 제목·접속 칸은 실제 배포 모드에서 실제 범위로(다른 모드는 예전 문구 그대로)
    assert re.search(r"backend\.mode === 'aws-start'\s*\?\s*AWS_START_SCOPE\.title\s*:\s*'배포 전에 팀원 접속부터 확인해요'", page)
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.accessLabel : '팀원 접속 방식'", page)
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.access : '확인 필요'", page)
    # A2: 요금 칸·확인란·남은 것
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.costLabel : '실제 예상 요금'", page)
    assert "AWS_START_SCOPE.budget}" in page                                      # 사용 범위 칸 아래 승인된 금액 상한(D-091 $5)을 따로 적는다
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.cost : '미산정'", page)
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.confirm : '예상 요금을 확인했어요'", page)
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.confirmDone : '✓ 예상 요금 확인\(승인 때 확인됨\)'", page)
    assert re.search(r"!feeConfirmed && \(isAwsStart \? AWS_START_SCOPE\.missing : '예상 요금 확인'\)", page)
    # 실제 배포 모드 안내 문장에서도 「예상 요금 확인」을 말하지 않는다
    aws_copy = page[page.index("if (backend.mode === 'aws-start') {"):page.index("if (backend.mode === 'engine') {")]
    assert "예상 요금" not in aws_copy and "범위" in aws_copy


def test_project_start_shows_the_real_scope_in_aws_start_mode():
    page = _read("legacy/pages/ProjectStart/ProjectStartPage.tsx")
    assert "import { AWS_START_SCOPE } from '../../../lib/awsStartScope'" in page
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.chip : '팀 테스트 · 7일 · \$10'", page)
    goal = page[page.index("function GoalConfirmation("):page.index("export default function ProjectStartPage")]
    assert "AWS_START_SCOPE.goalNote" in goal and "isAwsStart" in goal
    # 긴 범위 칩이 제목을 한 글자씩 세로로 밀지 않게: 자리가 모자라면 칩이 다음 줄로 가고, 제목은 낱말 단위로만 나뉜다
    css = _read("legacy/pages/ProjectStart/ProjectStartPage.css")
    rule = lambda name: css[css.index(name + " {"):css.index("}", css.index(name + " {"))]
    assert "flex-wrap: wrap" in rule(".ps-header")
    assert "word-break: keep-all" in rule(".ps-title") and "flex: 1 1 auto" in rule(".ps-title")
    assert "nowrap" not in rule(".ps-summary-chip") and "flex-shrink: 0" not in rule(".ps-summary-chip")
    # #245 리뷰: 「직접 설명」 예시 카드도 실제 배포 모드에서는 7일·$10·희망 예산 문구를 보이지 않는다(값마다 분기)
    example = goal[goal.index("선택한 소스 · 직접 설명"):]
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.purpose : '팀 테스트'", example)
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.ttlShort : '7일'", example)
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.budgetLabel : '희망 예산'", example)
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.budgetValue : '\$10'", example)
    # 이 모드에는 예시 설계서가 없으므로 단추도 「예시」라고 하지 않는다
    assert re.search(r"label=\{isAwsStart \? AWS_START_SCOPE\.exampleNext : '다음 · 설계서 예시 보기'\}", example)
    assert "예시" not in _scope()["exampleNext"]
    assert re.search(r"isAwsStart\s*\?\s*AWS_START_SCOPE\.goalNote\s*:\s*'예시 목표예요\. \$10은 희망 예산이며 실제 예상 요금은 아직 미산정이에요\.'", example)
    for literal in (">팀 테스트<", ">7일<", ">$10<", ">희망 예산<"):
        assert literal not in example, literal                                   # 분기 없이 박힌 예시 값이 남지 않는다


def test_narrow_screens_stack_instead_of_squeezing():
    # 좁은 화면 규칙은 바깥 레이아웃이 불러야 적용된다. 옆 칸·표는 창 폭이 아니라 본문·표가 **실제로 가진 폭**으로 쌓는다(#287 자동 리뷰:
    # 창 폭 900px 규칙은 바로 위 901px에서 표가 다시 눌렸다). 사이드바만 창 폭으로 위로 올린다
    assert "import './narrow.css'" in _read("legacy/layouts/AppLayout/AppLayout.tsx")
    narrow = _read("legacy/layouts/AppLayout/narrow.css")
    assert "@media (max-width: 900px)" in narrow and ".ps-screen { flex-direction: column; }" in narrow
    assert "container: main / inline-size" in narrow and "container: table / inline-size" in narrow
    main_rules = narrow[narrow.index("@container main"):narrow.index("@container table")]
    for rail in (".ps-design-rail", ".ps-deploy-approval-rail", ".ps-cleanup-rail", ".ps-ops-resource-list", ".ps-deploy-aws-permissions"):
        assert rail in main_rules, rail
    assert "content: attr(data-label)" in narrow
    # 한 칸씩 쌓으면 머리 행을 숨기므로, 칸마다 열 이름을 갖고 있어야 값의 뜻을 안다
    for page, labels in (("legacy/pages/Design/DesignPage.tsx", ("판단", "근거", "사양", "왜 필요한가", "표시")),
                         ("legacy/pages/Deploy/DeployPage.tsx", ("사양", "상태")),
                         ("legacy/pages/Cleanup/CleanupPage.tsx", ("정리 계획", "현재 상태", "보존 기간", "저장 비용", "대상", "확인 상태", "상세", "다시 할 일", "실패 사유"))):
        text = _read(page)
        for label in labels:
            assert re.search(r"data-label=(\"|\{`)" + label, text), (page, label)
    # 위의 이름 목록은 다른 표에 같은 이름이 있으면 빠진 행을 못 잡는다. 머리 행을 숨기는 표의 **모든 데이터 행**을 훑어
    # 첫 칸(행 제목) 뒤의 칸마다 열 이름이 있는지 본다
    row_open = re.compile(r"<div className=.*ps-(cleanup|design-table|deploy-approval)-row(?![-\w])")
    seen = 0
    for page in ("legacy/pages/Design/DesignPage.tsx", "legacy/pages/Deploy/DeployPage.tsx", "legacy/pages/Cleanup/CleanupPage.tsx"):
        lines = _read(page).split("\n")
        for i, line in enumerate(lines):
            if not row_open.search(line) or "--head" in line:
                continue
            indent = len(line) - len(line.lstrip())
            end = next(j for j in range(i + 1, len(lines)) if lines[j].startswith(" " * indent + "</div>"))
            cells = [t.lstrip() for t in lines[i + 1:end]
                     if len(t) - len(t.lstrip()) == indent + 2 and t.lstrip().startswith("<") and not t.lstrip().startswith("</")]
            assert len(cells) >= 2, (page, i + 1)
            assert all("data-label=" in c for c in cells[1:]), (page, i + 1, cells)
            seen += 1
    assert seen >= 10, seen


# ---- 누락 점검(2026-12-04 15시대)에서 남은 실제 배포 모드 문구 ----
def test_remaining_deploy_copy_in_aws_start_mode():
    """요청서 「예상 요금」 카드·개요 체크리스트·승인 조건 문장·오른쪽 확인 칸도 실제 배포 모드에서는 범위·금액 상한으로 말한다(#245가 남긴 곳)."""
    # 설계 화면의 「사용 기간」: 실제 배포 모드는 설계서의 ttl_days를 쓰지 않는다 — 목표 확인 화면과 같은 문구를 쓴다. 다른 모드는 예전 그대로
    container = _read("legacy/pages/Design/DesignPageContainer.tsx")
    assert "import { AWS_START_SCOPE } from '../../../lib/awsStartScope'" in container and "useBackendMode()" in container
    assert re.search(r"backend\.mode === 'aws-start' \? AWS_START_SCOPE\.ttl : undefined", container)
    assert "mapApiToDesignDocument(work.analysis, work.prepared, DESIGN_PURPOSE, usagePeriod)" in container
    # 분석 전에는 예시 설계서(7일 · RDS · 희망 예산)를 보이지 않는다 — 이 모드의 범위와 전부 다르다
    assert "const hideExample = !real && backend.mode === 'aws-start'" in container
    assert "exampleUnavailable={hideExample ? AWS_START_SCOPE.designEmpty : undefined}" in container
    page = _read("legacy/pages/Design/DesignPage.tsx")
    body = page[page.index("export default function DesignPage("):]
    assert body.index("if (exampleUnavailable)") < body.index("<DesignDocument ")          # 예시를 그리기 전에 빈 상태로 끝낸다
    empty = _scope()["designEmpty"]
    assert "분석하면" in empty and "7일" not in empty and "RDS" not in empty
    # 배포 체크리스트의 셋째 항목은 이 모드에서 요금이 아니라 사용 범위다
    deploy = _read("legacy/pages/Deploy/DeployPage.tsx")
    assert re.search(r"isAwsStart && item\.id === 'fee' \? AWS_START_SCOPE\.checklistFeeLabel : item\.label", deploy)
    assert _scope()["checklistFeeLabel"] == "03 사용 범위"
    mapper = _read("legacy/pages/Design/mapApiToDesignDocument.ts")
    assert "usagePeriod: string = '설계서의 ttl_days를 따라요'" in mapper and "usagePeriod,\n" in mapper
    page = _read("legacy/pages/Deploy/DeployPage.tsx")
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.feeTitle : '2\. 예상 요금'", page)
    assert "AWS_START_FEE_CARDS" in page and "AWS_START_SCOPE.budget" in page
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.conditionText\s*:\s*'계정·권한 확인 \+ 팀 접속 범위 결정 \+ 예상 요금 확인 \+ 사용자의 명시적 승인'", page)
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.checkLabel : '예상 요금 확인'", page)
    assert re.search(r"isAwsStart && item\.id === 'fee' \? AWS_START_SCOPE\.checklistFee : item\.description", page)


def test_ops_copy_in_aws_start_mode():
    """운영 화면: 「팀이 앱을 사용할 수 있는지」·「팀원용 테스트 주소」·「삭제는 정리 화면에서」·「만료까지 N일」(설계서 기한 태그)을 실제 배포 모드에서 쓰지 않는다."""
    page = _read("legacy/pages/Ops/OpsPage.tsx")
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.opsTitle : '팀이 앱을 사용할 수 있는지 확인해요'", page)
    assert re.search(r"isAwsStart \? AWS_START_SCOPE\.opsAddressTitle : '팀원용 테스트 주소'", page)
    mapper = _read("legacy/pages/Ops/mapApiToOpsData.ts")
    assert "awsStart.addressText" in mapper and "awsStart.deleteNote" in mapper and "awsStart.expiry" in mapper
    assert not re.search(r"^import (?!type )", mapper, re.M)                          # Node로 직접 실행하는 시험 때문에 타입 import만(test_ops_attention_frontend.py)
    container = _read("legacy/pages/Ops/OpsPageContainer.tsx")
    for key in ("opsAddressText", "opsAddressBadge", "opsDelete", "opsExpiry"):
        assert f"AWS_START_SCOPE.{key}" in container, key
    assert "mapOpsStatusToOverview(response, backend.mode === 'aws-start' ? AWS_START_OPS_COPY : null)" in container   # 모드를 넘겨야 분기가 실제로 쓰인다
    # #251 리뷰: 조회 전 화면도 실제 배포 모드면 「외부 접속 없음」(조회 결과가 아니라 모드의 전제), 상세 행은 「만료까지」가 아닌 규칙 레이블
    assert "emptyOverview(backend.label, backend.mode === 'aws-start' ? AWS_START_OPS_COPY : null)" in container
    empty = container[container.index("function emptyOverview("):container.index("const AWS_START_OPS_COPY")]
    assert "awsStart ? { badgeLabel: awsStart.addressBadge, url: awsStart.addressText }" in empty
    assert "{ label: awsStart.expiryLabel, value: awsStart.expiry }" in mapper and "AWS_START_SCOPE.opsExpiryLabel" in container
    assert "만료" not in _scope()["opsExpiryLabel"]


def test_teardown_card_shows_one_deadline():
    """되돌리기 카드에 「정리 기한」(+60분)과 「스스로 지워요」(+50분)가 따로 나와 시각이 둘이었다 — 서버의 자동 되돌리기 시각 하나로 말한다."""
    card = (REPO / "frontend/src/legacy/components/Teardown/Teardown.tsx").read_text(encoding="utf-8")
    assert "state.auto_teardown_at" in card and "const shown = autoAt ?? deadline" in card
    assert "new Date(state.auto_teardown_at).toLocaleTimeString" not in card       # 자동 삭제 시각을 따로 한 번 더 적지 않는다
    assert card.count("shown.toLocaleTimeString") == 1 and "deadline.toLocaleTimeString" not in card   # 정리 기한 시각 표기는 한 곳뿐
    assert "정리 기한" in card
    # 50분 삭제는 CPC가 켜져 있을 때의 시도다(D-091 ①과 2026-12-05(토) 보탬) — 조건 없이 「서버가 스스로 지워요」라고 하지 않는다
    assert "CPC를 켜 두면 이때 지우기를 시도해요" in card and "MFA 코드를 넣어야 이어져요" in card
    assert "서버가 이때 스스로 지워요" not in card and "이어서 지워요" not in card
    # 다 지우지 못한 뒤의 재시도도 같은 타이머다(`web_backend.py`의 `_schedule`) — 시각만 말하지 않고 조건을 함께 말한다(#276 자동 리뷰)
    retry = card[card.index("{state.next_retry_at && state.status !== 'done'"):card.index("{askCode && (")]
    assert "CPC를 켜 두면" in retry and "다시 지우기를 시도해요" in retry and "MFA 코드를 넣어야 이어져요" in retry
    # 화면 어디서도 CPC·서버가 앞으로 「지운다」고 단정하지 않는다(지난 일 「지웠어요」와 「지워야 해요」는 약속이 아니다)
    shown_text = "\n".join(l for l in card.splitlines() if not l.lstrip().startswith(("//", "{/*")))
    assert "지워요" not in shown_text and "스스로 지울 때" not in shown_text
    # EC2 종료는 예약이고, 접속용 자원은 그 예약으로 지워지지 않는다
    assert "종료되도록 예약해 둬요" in card and "접속용 자원" in card


def test_new_scope_phrases_use_the_server_minutes():
    scope = _scope()
    for key in ("opsDelete", "opsExpiry", "checklistFee", "conditionText"):
        assert "50분" in scope[key], key
    # 「50분 뒤 삭제」를 말하는 문구는 모두 CPC를 켜 둬야 한다는 조건을 함께 말한다(D-091 ①과 2026-12-05(토) 보탬)
    deleting = {k: v for k, v in scope.items() if "50분" in v and ("삭제" in v or "지우" in v)}
    assert {"chip", "ttl", "ttlShort", "goalNote", "confirm", "checklistFee", "conditionText", "opsDelete", "opsExpiry"} <= set(deleting)
    for key, value in deleting.items():
        assert "CPC" in value and "켜" in value and "시도" in value, key
        assert "자동 삭제" not in value and "자동으로 지워" not in value and "스스로 지워" not in value, key
    page = _read("legacy/pages/Deploy/DeployPage.tsx")
    footnote = next(l for l in page.splitlines() if "footnote:" in l and "50분" in l)
    assert "CPC를 켜 두면" in footnote and "지우기를 시도해요" in footnote and "MFA" in footnote
    assert "스스로 지우고" not in page and "접속용" in footnote
