# L2(실제 AWS) 시험 설정 예시 — 복사해서 쓴다:
#   cp l2_env.example.sh l2_env.sh      # l2_env.sh는 git에 올라가지 않는다(.gitignore)
#   (편집기로 l2_env.sh를 열어 ACCT를 실제 12자리 계정 번호로 바꾼다)
#   source l2_env.sh
# 키와 MFA 코드는 이 파일에 쓰지 않는다. 키는 ~/.aws의 프로파일에만, MFA 코드는 실행할 때 직접 입력한다.
ACCT=000000000000                                  # 12자리 계정 번호로 바꾼다(꺾쇠·설명 없이 숫자만)
export SERVER_GUARD_REGION=ap-southeast-2          # 시험 계정의 리전(기본은 ap-northeast-2)
export SERVER_GUARD_AWS_PROFILE=sg-tester          # ~/.aws의 프로파일 이름
export SERVER_GUARD_ROLE_ARN=arn:aws:iam::${ACCT}:role/sg-cleanup-test
export SERVER_GUARD_MFA_SERIAL=arn:aws:iam::${ACCT}:mfa/sg-tester
export SERVER_GUARD_ACCOUNT_ID=${ACCT}             # 승인한 시험 계정 번호 — 역할 ARN과 별도로 고정(없으면 실행하지 않음, 다르면 MFA 코드를 묻기 전에 중단)
# 정리 세션은 승인 팀 계정 번호 파일도 필요하다(D-084 ⑤′): 저장소 밖 ~/.config/server-guard/approved_team_account_id 에 팀 시험 계정 번호 12자리 한 줄(이 파일과 따로 둔다). 없거나 위 번호와 다르면 MFA 코드를 묻기 전에 중단
# 실제 AWS 호출 승인(SERVER_GUARD_ALLOW_REAL_AWS)은 여기에 넣지 않는다 — 실행할 때 --approve로 매번 직접 명시한다.
