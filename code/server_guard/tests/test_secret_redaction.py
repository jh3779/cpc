"""비밀값 가림 — 감사 기록(audit.scrub)·Discord 오류 문장(discord_channel.redact)·LLM 전송 전 파일 내용(analyzer_llm).

불변 조건
  R1 GitHub 토큰(gh[pousr]_…·github_pat_…)도 AWS 키·sk- 키·개인 키처럼 감사 기록과 Discord 문장에서 가린다.
  R2 LLM에 보내는 프롬프트에는 알려진 비밀값 모양이 없다(개인 키는 본문 줄까지 블록째 가린다). 비밀값이 없는 파일은 한 글자도 바꾸지 않는다.
  R3 LLM 근거 검증은 **보낸 것(가린 판)**과 대조한다 — 비밀값이 없는 줄의 정상 인용은 그대로 채택한다.
  R4 가린 자리에 걸친 인용(가림 표시 전체·일부 포함)과 원본 비밀값을 그대로 쓴 인용은 거절한다(보수적).
  R5 보낸 뒤 파일이 바뀌면(비밀값만 바뀌어도) 보류한다 — 신선도는 원본 바이트의 해시로 본다.
가짜 비밀값은 조각을 이어 붙여 만든다(이 시험 파일 자체가 저장소 비밀값 검사에 걸리지 않게)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

import pytest

from server_guard.analyzer import merge_with_report
from server_guard.analyzer_llm import suggest_profile
from server_guard.analyzer_rules import ProjectProfile
from server_guard.audit import scrub
from server_guard.discord_channel import redact

GH = {k: "gh" + k + "_" + "Q7" * 18 for k in "pousr"}               # 개인·OAuth·사용자-서버·서버-서버·갱신 토큰 모양
PAT = "github" + "_pat_" + "11AB" * 6 + "_" + "cd" * 10
AWS = "AK" + "IA" + "Z" * 16
DISCORD = {"bot": "M" + "Tk" * 12 + "." + "Gx7_a1" + "." + "q-_9" * 8, "webhook": "https://discord.com/api/web" + "hooks/" + "1" * 18 + "/" + "aB3_" * 16}
SK = "s" + "k-" + "proj-" + "Ab9" * 8
PEM_BODY = "MIIEowIBAAKCAQEAsyntheticBodyLine0123456789"
PEM = "-----BEGIN RSA " + "PRIVATE KEY-----\n" + PEM_BODY + "\n-----END RSA " + "PRIVATE KEY-----"
ALL = [*GH.values(), PAT, AWS, SK]


def write(root, path, content):
    p = root / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")


def p(field, value, path, evidence):
    return {"field": field, "value": value, "evidence": {"path": path, "value": evidence}}


def sent(root, profile, items=()):
    prompts = []

    def llm(prompt):
        prompts.append(prompt)
        return {"suggestions": list(items)}
    result = suggest_profile(root, profile, llm)
    return result, (prompts[0] if prompts else ""), merge_with_report(profile, result)


def payload_files(prompt):
    return {f["path"]: f["content"] for f in json.loads(prompt.split("DATA_JSON:\n", 1)[1])["files"]}


# ---------------------------------------------------------------- R1 감사 기록·Discord
@pytest.mark.parametrize("token", [*GH.values(), PAT], ids=[*(f"gh{k}_" for k in GH), "github_pat_"])
def test_r1_audit_scrubs_github_tokens(token):
    assert scrub({"reason": f"GitHub 응답 오류: {token}"}) == {"reason": "<redacted>"}


@pytest.mark.parametrize("token", [*GH.values(), PAT], ids=[*(f"gh{k}_" for k in GH), "github_pat_"])
def test_r1_discord_redacts_github_tokens(token):
    out = redact(f"실패 {token} 끝")
    assert token not in out and token[4:16] not in out and out.startswith("실패 ") and out.endswith(" 끝")


@pytest.mark.parametrize("secret", list(DISCORD.values()), ids=list(DISCORD))
def test_r1_discord_tokens_and_webhook_urls_are_redacted_everywhere(secret):
    assert scrub({"reason": f"전송 실패 {secret}"}) == {"reason": "<redacted>"}
    out = redact(f"실패 {secret} 끝")
    assert secret[-20:] not in out and out.startswith("실패 ") and out.endswith(" 끝")


# 기존 Discord 문장 가림이 토큰으로 보던 모양 전부를 감사 기록·LLM 전송·저장소 검사도 본다(#285 자동 리뷰) — 가운데 7자, 첫 토막 30자,
# M·N·O가 아닌 첫 글자, 앞에 글자가 붙은 경우
WIDE = {"middle7": "M" + "Tk" * 12 + "." + "Gx7_a1b" + "." + "q-_9" * 8,
        "first30": "O" + "Dk4" * 9 + "ab" + "." + "Gx7_a1" + "." + "q-_9" * 8,
        "other-start": "Z" + "Tk" * 12 + "." + "Gx7_a1" + "." + "q-_9" * 8,
        "glued": "token" + "M" + "Tk" * 12 + "." + "Gx7_a1" + "." + "q-_9" * 8}


@pytest.mark.parametrize("token", list(WIDE.values()), ids=list(WIDE))
def test_r1_every_shape_the_discord_redaction_knew_is_hidden_from_audit_and_llm(tmp_path, token):
    assert scrub({"reason": f"전송 실패 {token}"}) == {"reason": "<redacted>"}
    assert token[-27:] not in redact(f"실패 {token} 끝")
    write(tmp_path, "main.py", f'import flask\nT = "{token}"\n')
    _, prompt, _ = sent(tmp_path, ProjectProfile("x"))
    assert prompt and token[-27:] not in prompt


# 같은 웹훅을 가리키는 다른 표기(#285 자동 리뷰: 호스트 대문자). 호스트·스킴은 대소문자를 가리지 않고, API 버전 칸·포트·끝 점도 붙을 수 있다
_TAIL = "1" * 18 + "/" + "aB3_" * 16
HOOKS = {"upper-host": "https://DISCORD.com/api/web" + "hooks/" + _TAIL,
         "mixed-all": "HTTPS://Ptb.Discord.COM/API/Web" + "Hooks/" + _TAIL,
         "app-domain": "https://DiscordApp.com/api/web" + "hooks/" + _TAIL,
         "api-version": "https://discord.com/api/v10/web" + "hooks/" + _TAIL,
         "port": "https://discord.com:443/api/web" + "hooks/" + _TAIL,
         "trailing-dot": "https://canary.discord.com./api/web" + "hooks/" + _TAIL}


@pytest.mark.parametrize("url", list(HOOKS.values()), ids=list(HOOKS))
def test_r1_other_spellings_of_a_webhook_url_are_hidden_from_audit_discord_and_llm(tmp_path, url):
    assert scrub({"reason": f"전송 실패 {url}"}) == {"reason": "<redacted>"}
    out = redact(f"실패 {url} 끝")
    assert url[-20:] not in out and out.startswith("실패 ") and out.endswith(" 끝")
    write(tmp_path, "main.py", f'import flask\nHOOK = "{url}"\n')
    _, prompt, _ = sent(tmp_path, ProjectProfile("x"))
    assert prompt and url[-20:] not in prompt


def test_r1_discord_redacts_a_private_key_block():
    out = redact(f"오류\n{PEM}\n끝")
    assert PEM_BODY not in out and "PRIVATE KEY" not in out and out.startswith("오류") and out.endswith("끝")


@pytest.mark.parametrize("text", [
    "ghost_" + "Q7" * 18,                                 # gh + 다른 글자 (토큰 접두어 아님)
    "gh" + "x_" + "Q7" * 18,
    "gh" + "s_" + "short",
    "flask-" + "sqlalchemy-extended-utils-x",             # 낱말 안의 sk- (경계가 없는 sk-는 키가 아니다)
    "proj_<PROJ>",
    "Module" + "a" * 20 + ".method.value",                              # 점으로 이어진 긴 이름(토막 길이가 토큰과 다르다)
    "https://discord.com/api/web" + "hooks/<ID>/<TOKEN>",               # 자리 표시
    "평범한 문장 req-0001 i-0001",
])
def test_r1_lookalike_words_are_left_alone(text):
    assert scrub({"note": text}) == {"note": text}
    assert redact(text) == text


# ---------------------------------------------------------------- R2 LLM 전송 전 가림
def test_r2_prompt_carries_no_known_secret_shape(tmp_path):
    write(tmp_path, "main.py", "import flask\n" + "".join(f'T{i} = "{s}"\n' for i, s in enumerate(ALL)))
    write(tmp_path, "README.md", f"deploy key:\n{PEM}\nend\n")
    result, prompt, _ = sent(tmp_path, ProjectProfile("x"))
    assert prompt
    for s in ALL:
        assert s not in prompt and s[4:16] not in prompt
    assert PEM_BODY not in prompt and "PRIVATE KEY" not in prompt
    files = payload_files(prompt)
    assert files["main.py"].startswith("import flask\n") and files["main.py"].count("<redacted>") == len(ALL)
    assert files["README.md"] == "deploy key:\n<redacted>\nend\n"
    # 결과 객체(감사·평가 기록으로 옮겨지기 쉽다)에도 원본 비밀값이 남지 않는다 — 보낸 내용과 같은 가린 판만 있다
    assert not any(s in repr(result) for s in [*ALL, PEM_BODY])
    assert {f.path: f.content for f in result.files} == files


def test_r2_a_private_key_header_without_an_end_line_hides_the_rest_of_the_file(tmp_path):
    write(tmp_path, "main.py", "import flask\n")
    write(tmp_path, "README.md", "intro\n-----BEGIN " + f"PRIVATE KEY-----\n{PEM_BODY}\ntrailing\n")
    _, prompt, _ = sent(tmp_path, ProjectProfile("x"))
    assert payload_files(prompt)["README.md"] == "intro\n<redacted>"


def test_r2_files_without_secrets_are_sent_byte_for_byte(tmp_path):
    text = ("import flask\n# ghost_" + "Q7" * 18 + "\n# proj_<PROJ>\n"
            "# flask-" + "sqlalchemy-extended-utils-x\n# literal <redacted> marker\n")
    write(tmp_path, "main.py", text)
    result, prompt, _ = sent(tmp_path, ProjectProfile("x"))
    assert payload_files(prompt) == {"main.py": text}
    assert [f.redactions for f in result.files] == [0]


# ---------------------------------------------------------------- R3·R4 근거 검증은 보낸 판과 대조
SERVER = 'from flask import Flask\napp = Flask(__name__)\nTOKEN = "{tok}"\napp.run(port=5000)\n'
SERVER_SECRET_LINE = 'from flask import Flask\napp = Flask(__name__)\napp.run(port=5000, key="{tok}")\n'


def test_r3_a_normal_citation_in_a_file_with_a_secret_is_still_adopted(tmp_path):
    write(tmp_path, "main.py", SERVER.format(tok=GH["s"]))
    _, _, report = sent(tmp_path, ProjectProfile("x"), [p("framework", "flask", "main.py", "from flask import Flask"),
                                                        p("port", 5000, "main.py", "app.run(port=5000)")])
    assert report.status == "merged" and report.profile.framework == "flask" and report.profile.port == 5000
    assert not any(GH["s"] in e.value or "<redacted>" in e.value for e in report.profile.evidence)


def test_r4_citing_the_redacted_line_as_the_model_saw_it_is_rejected(tmp_path):
    write(tmp_path, "main.py", SERVER_SECRET_LINE.format(tok=AWS))
    _, prompt, report = sent(tmp_path, ProjectProfile("x"),
                             [p("framework", "flask", "main.py", "from flask import Flask"),
                              p("port", 5000, "main.py", 'app.run(port=5000, key="<redacted>")')])
    assert 'app.run(port=5000, key="<redacted>")' in payload_files(prompt)["main.py"]   # 모델은 가린 줄을 이렇게 보았다
    assert report.profile.port == "unknown" and ("port", "redacted_evidence") in report.rejected
    assert report.profile.framework == "flask"                                   # 다른 정상 인용은 그대로


@pytest.mark.parametrize("evidence", ['acted>"\nfrom flask import Flask', 'KEY = "<redacted>"\nfrom flask import Flask',
                                      '>"\nfrom flask import Flask'])
def test_r4_a_citation_touching_part_of_the_mask_is_rejected(tmp_path, evidence):
    """인식된 근거(from flask import Flask)를 담고 있어도 가린 자리에 걸치면 원본 그대로의 글이 아니다 — 거절."""
    write(tmp_path, "main.py", f'KEY = "{SK}"\nfrom flask import Flask\napp = Flask(__name__)\n')
    _, _, report = sent(tmp_path, ProjectProfile("x"), [p("framework", "flask", "main.py", evidence)])
    assert report.profile.framework == "unknown" and ("framework", "redacted_evidence") in report.rejected
    assert not any("<redacted>" in e.value or "acted>" in e.value for e in report.profile.evidence)


def test_r4_citing_the_original_secret_line_is_rejected(tmp_path):
    write(tmp_path, "main.py", SERVER_SECRET_LINE.format(tok=AWS))
    _, _, report = sent(tmp_path, ProjectProfile("x"),
                        [p("port", 5000, "main.py", f'app.run(port=5000, key="{AWS}")')])
    assert report.profile.port == "unknown" and ("port", "evidence_not_found") in report.rejected
    assert not any(AWS in e.value for e in report.profile.evidence)


def test_r4_a_literal_marker_in_a_file_that_was_not_redacted_is_not_treated_as_a_mask(tmp_path):
    write(tmp_path, "main.py", 'from flask import Flask\napp = Flask(__name__)\nopen("<redacted>.txt", "w")\n')
    _, _, report = sent(tmp_path, ProjectProfile("x"), [p("needs.storage", "files", "main.py", 'open("<redacted>.txt", "w")')])
    assert report.profile.needs.storage == "files"


# ---------------------------------------------------------------- R5 신선도는 원본 바이트로
def test_r5_changing_only_the_secret_after_sending_holds_everything(tmp_path):
    write(tmp_path, "main.py", SERVER.format(tok=GH["o"]))
    profile = ProjectProfile("x")
    result = suggest_profile(tmp_path, profile, lambda _: {"suggestions": [p("framework", "flask", "main.py", "from flask import Flask")]})
    write(tmp_path, "main.py", SERVER.format(tok=GH["u"]))                     # 가린 판은 같지만 원본은 바뀌었다
    report = merge_with_report(profile, result)
    assert report.status == "held" and report.profile == profile


def test_r5_unchanged_files_with_a_secret_are_fresh(tmp_path):
    write(tmp_path, "main.py", SERVER.format(tok=GH["o"]))
    (tmp_path / "README.md").write_bytes(b"\xef\xbb\xbf" + f"token {GH['r']}\n".encode())   # BOM까지 원본 바이트 그대로 해시한다
    result, _, report = sent(tmp_path, ProjectProfile("x"), [p("framework", "flask", "main.py", "from flask import Flask")])
    assert report.status == "merged"
    assert {f.path: f.redactions for f in result.files} == {"main.py": 1, "README.md": 1}
    assert {f.path: f.sha256 for f in result.files} == {n: hashlib.sha256((tmp_path / n).read_bytes()).hexdigest() for n in ("main.py", "README.md")}


# ---------------------------------------------------------------- 측정 실행기 사전 점검(API 호출 없음)
def test_eval_preflight_stops_before_calling_when_a_fixture_needed_redaction(tmp_path, monkeypatch):
    """시험지는 비밀값 없는 합성 프로젝트여야 한다 — 가린 채 보내면 측정 입력이 원본과 달라지므로 호출 전에 멈춘다."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evaluation"))
    import run_llm_eval
    write(tmp_path / "projects" / "clean", "main.py", "import flask\n")
    write(tmp_path / "projects" / "leaky", "main.py", f'import flask\nKEY = "{AWS}"\n')
    monkeypatch.setattr(run_llm_eval, "FIXTURES", tmp_path)
    run_llm_eval.preflight({"clean": {}})                                        # 가릴 것이 없으면 통과
    with pytest.raises(SystemExit, match="secret_redacted") as stopped:
        run_llm_eval.preflight({"clean": {}, "leaky": {}})
    assert AWS not in str(stopped.value)
