# D5 #65 모의 검증 증적

이 디렉터리의 실행 증적은 코드 커밋 `2befd03f25e85352685477aa45c96de55fcbfc74` 및 트리 `271fe33f100386f74d56a00ac719975ae1af7954`에서 기록했다. 최초 Base는 `1f3c37079b1bfb41785cc01342a63985e8cd0551`이다. 후속 증적 커밋의 검증 기록은 별도 최종 증적 ZIP에 보관한다.

- 출처 ZIP `D5-65-D08-02h-verification-evidence.zip`
- 출처 ZIP SHA-256 `1e2c94d77026742748f7aea759dc2fe8aa273204e72a3331e6c1971075e240d7`
- 모의 plan identity `1ef45f10d38e7d4e2e8c175f39d8e9e3484bacf197517871a03c5c9aafc2331c`
- 456행 전부 synthetic mock. 계획·감사·결과 일치, 재생 456행, unavailable 0. 합성 점수는 실제 모델 정확도나 개선 효과를 뜻하지 않는다.
- 집중 시험 48건 통과. 별도 E/U·변조 22건은 48건에 포함된 시험을 다시 실행한 수치다.
- 기존 스냅샷 98건 통과. 공식 CI 1599 passed, 4 skipped. `a2a` 미설치 3건, `mcp` 미설치 1건.
- 보고된 실제 LLM·AWS·GCP API 호출 0회. 실행은 `env -i`와 `unshare -Urn`을 사용했다. 각 로그에 네임스페이스 및 외부 라우트 차단 확인이 있으며, 공식 CI에서만 루프백을 활성화했다. 증적 범위는 해당 실행과 코드이며 OS 전체의 키 접근에 대한 독립 감사는 포함하지 않는다.
- L02에서 발전과 전체 상한이 함께 걸리는 경계의 두 분기를 각각 독립 입증하지 않았다. R01은 부분 충족으로 유지한다. 개별 요구 단위의 표현 가능성·후속 판단, 사람 검토와 응답 해시의 연결, 동일 의미 등급에서의 위험 악화 판정은 공식 평가 전 후속 범위다.
- 상위 원본 아카이브 4개와 #59 코드 재사용 가능성은 미확인이다.

## 재현

[평가 도구 README](../README.md)의 환경·고정 객체 준비 및 격리 절차를 따른다. 준비한 격리 셸에서 `$py runner.py verify evidence/mock-456`과 `$py runner.py replay evidence/mock-456/results.json`을 실행한다. 기존 보고서가 인용하는 `run-offline.sh`는 당시 로컬 작업공간 구조에 의존한다. 제출 디렉터리의 실행 진입점은 평가 도구 README에 있는 절차다. 해시는 파일 간 일관성과 출처 대조에 사용하며 독립적인 위변조 방지 인증을 제공하지 않는다.

## 제출 파일 및 SHA-256

원본 ZIP과 세 모의 JSON의 바이트를 보존했다. 텍스트 사본의 로컬 홈 경로는 `$HOME`, JUnit 호스트 속성은 `[redacted-host]`로 마스킹했다. 허용 목록의 로그 4개는 Git 공백 검사를 위해 줄 끝 공백만 사본에서 정리했다. 아래 표는 이 INDEX를 제외한 모든 제출 파일의 원본과 제출본 해시를 대조한다.

| 제출 파일 | 원본 SHA-256 | 제출 SHA-256 | 마스킹 |
| --- | --- | --- | --- |
| `ci-skip-reasons.txt` | 5b2a98114d2c6fbc42118d4222665a71052bd552a2300fa0e2ee880c65775f57 | 753a08874fef4653bd589cba655981c2bad2814a4c1320f3b5e424cac825947b | 홈 경로 4곳 |
| `final-audit-cases/audit-cases.xml` | 04546487cdfbe85f783838e46be53f003e28536c8fc07a4f38f7003784e78b59 | 54f31c21569ec2790faae07419294d31084ae5c1d0757e0c20b710776dccf492 | 호스트 1곳 |
| `final-audit-cases/run.exit` | 9a271f2a916b0b6ee6cecb2426f0b3206ef074578be55d9bc94f6f3fe3ab86aa | 9a271f2a916b0b6ee6cecb2426f0b3206ef074578be55d9bc94f6f3fe3ab86aa | 없음 |
| `final-audit-cases/run.log` | 5df5ca659b96c05c7a0714662c332abae33a6426fb2535c5649116cf2fc9e988 | 2aa1c26c21edba90dc3998659635cc3087461b4d15508047efea8a42d1a8efcd | 줄 끝 공백 1곳 정리 |
| `final-ci/ci.xml` | 776cfba37e86295dde13bfb5ba9d416203ab1ad06be9d3c39de2126de78129a9 | 4aa7f18a28bf087c1b7f181ee2aa07a80e40e9723baf7dcc39f757ee6ad11fa5 | 홈 경로 4곳, 호스트 1곳 |
| `final-ci/run.exit` | 9a271f2a916b0b6ee6cecb2426f0b3206ef074578be55d9bc94f6f3fe3ab86aa | 9a271f2a916b0b6ee6cecb2426f0b3206ef074578be55d9bc94f6f3fe3ab86aa | 없음 |
| `final-ci/run.log` | 6e10e8ff744783ce7fa676e4fc4462ff133fd88f485bc7f9824a0a6e4aa38231 | 2bf4e30a516b79976a21375a5838bb2b07adc7100e2091eb51393d8925e60845 | 줄 끝 공백 1곳 정리 |
| `final-git.txt` | 24d55030532ea5ac1acaa689ff0df2a4249d5bf919614eba167487f5a0c27dbd | 24d55030532ea5ac1acaa689ff0df2a4249d5bf919614eba167487f5a0c27dbd | 없음 |
| `final-snapshot/run.exit` | 9a271f2a916b0b6ee6cecb2426f0b3206ef074578be55d9bc94f6f3fe3ab86aa | 9a271f2a916b0b6ee6cecb2426f0b3206ef074578be55d9bc94f6f3fe3ab86aa | 없음 |
| `final-snapshot/run.log` | 5772f1d66e28fd5d7402b6ccc3d06ac78905dcb97a6a6e92c13b60516de08331 | 9a7f658f176dd4b56e9165422f6425dce6bb967ca1ece5a4bb4f169d3f7fab26 | 줄 끝 공백 1곳 정리 |
| `final-snapshot/snapshot.xml` | 1fd70fab7451edbdc0c651af4eb60eff2f4826f16adbe85774993682074dcf42 | e2b2e2aee8331d347d890aa05adcf334a3388d50aef7ab7adfb6bd046a96038a | 호스트 1곳 |
| `final-targeted/audit-verification.json` | a99f1fe9553726eb1982b493cb2381734428284620eb3d3a85cbfdbb993ade87 | a99f1fe9553726eb1982b493cb2381734428284620eb3d3a85cbfdbb993ade87 | 없음 |
| `final-targeted/replay.json` | 3e26e62f44ef936b298dac24d9e807998f6097dd26ce873fc954502c08cd5b8f | 3e26e62f44ef936b298dac24d9e807998f6097dd26ce873fc954502c08cd5b8f | 없음 |
| `final-targeted/run.exit` | 9a271f2a916b0b6ee6cecb2426f0b3206ef074578be55d9bc94f6f3fe3ab86aa | 9a271f2a916b0b6ee6cecb2426f0b3206ef074578be55d9bc94f6f3fe3ab86aa | 없음 |
| `final-targeted/run.log` | 9258d4d8d7d64d23761641be4deacfa4ee7b71dfb44de9a165838a491911244c | d2e240b15e75bd23c9d4a100e95709253d101958a92c81fd37e4af2ce998889a | 줄 끝 공백 1곳 정리 |
| `final-targeted/source-verification.json` | c2d33b990bef53ba3e93d275116a014bcd160c7c548b193d887242f83a495289 | c2d33b990bef53ba3e93d275116a014bcd160c7c548b193d887242f83a495289 | 없음 |
| `final-targeted/targeted.xml` | 16c9fb7ea49837b73ca8ec349e6f0a73e25a78a29bba16475178bc3deb65fc01 | afaa2fd140452e24802a653a32794e8e9e689d07a03e36d5ed1fe7d2750cea44 | 호스트 1곳 |
| `mock-456/audit.json` | 52e5d9cb40a2a764a1a98929949cef5683c2149adccf1d1a95ce6a725e4336f0 | 52e5d9cb40a2a764a1a98929949cef5683c2149adccf1d1a95ce6a725e4336f0 | 없음 |
| `mock-456/plan.json` | ea244a0243fac6b11621ffd586ffd98e14c0662a7022fff3b52ea351e5f27657 | ea244a0243fac6b11621ffd586ffd98e14c0662a7022fff3b52ea351e5f27657 | 없음 |
| `mock-456/results.json` | d0112eb2df24dfbee624925075100cfded9f41ae97fe889eb94f1736519437cd | d0112eb2df24dfbee624925075100cfded9f41ae97fe889eb94f1736519437cd | 없음 |
| `verification-report.txt` | b5a0a5e82e335b1b27ffb76bbf8b69b7cba99110a21cb453820a81f7704f2b75 | 0d64a189b34b904c7cff3cb65e045262a2e237686ce7ba0eca89ba331ca841f2 | 홈 경로 9곳 |
