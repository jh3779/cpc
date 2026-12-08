# 보안 취약점 신고

> **한 줄 요약**: 취약점의 세부 내용을 **공개 이슈에 쓰지 말고** GitHub의 비공개 신고(「Report a vulnerability」)로 알려 주세요.

## 신고하는 방법
1. 저장소의 **Security** 탭 → **Advisories** → **Report a vulnerability**를 누릅니다.
2. 이 버튼이 보이지 않으면, **세부 내용 없이** 「보안 문제를 비공개로 알리고 싶습니다」라는 이슈만 열어 주세요. 저장소 소유자(`jh3779`)가 비공개로 받을 방법을 안내합니다.

## 함께 알려 주면 좋은 것
- 어떤 피해가 가능한지(예: 승인 없이 삭제된다, 비밀값이 새어 나간다)
- 다시 만들 수 있는 순서와 확인한 커밋 SHA
- 환경(모의 / 실제 클라우드)과 관련 설정

실제 키·토큰·비밀번호·계정 번호·개인정보는 신고에도 넣지 마세요. 저장소에서 키처럼 보이는 값을 발견하면 **사용해 보지 말고** 위치만 알려 주세요.

## 시험할 때
- 본인이 권한을 가진 계정과 자원에서만 시험해 주세요. 기본 모의 환경은 실제 클라우드 없이 돌아갑니다([코드 안내](code/server_guard/README.md)).
- 다른 사람의 계정·자원에 접근하거나 서비스를 마비시키는 시험은 하지 말아 주세요.

## 범위와 응답
- 지원 대상은 `main`의 최신 커밋입니다.
- 작은 팀 프로젝트라 **응답 기한과 보상을 약속하지 않습니다.**
- 이미 알고 있는 틈은 [알려진 한계 목록](docs/03_safety-systems/알려진-한계-목록-20261207.md)에 공개해 두었습니다. 목록에 있는 항목이라도 **더 큰 영향이나 새 공격 경로**를 찾으면 신고해 주세요. 목록은 우리가 찾은 것이라 완전하지 않습니다.

## English
Please do not put vulnerability details in a public issue. Use **Security → Advisories → Report a vulnerability**. If that button is not available, open an issue that only asks for a private contact channel, without details. Only the latest `main` is considered. No response time or bounty is promised.
