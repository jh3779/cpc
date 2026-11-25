#!/usr/bin/env bash
# 비교 실험(기존 도구 vs 우리) 시드 자원 생성 — AWS CloudShell(서울)에서 본인 콘솔 권한으로 실행한다. 키를 만들 필요가 없다.
# 만드는 것은 전부 이름이 cmp-seed-* 이고 태그 cmp=20261119 가 붙는다(teardown.sh 가 이 태그·이름만 지운다).
# 정답 라벨은 cmp-truth.tsv 로 저장된다(나중에 채점용). 비용: t3.micro 4대 + 소형 볼륨, 몇 시간이면 수십 센트 이하(추정).
set -euo pipefail
export AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-ap-northeast-2}"
[ "$AWS_DEFAULT_REGION" = "ap-northeast-2" ] || { echo "서울(ap-northeast-2)에서만 실행합니다."; exit 1; }
TAG=20261119
AMI="${AMI:-$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 --query Parameter.Value --output text)}"
SUBNET="${SUBNET:-$(aws ec2 describe-subnets --filters Name=default-for-az,Values=true --query 'Subnets[0].SubnetId' --output text)}"
AZ="${AZ:-$(aws ec2 describe-subnets --subnet-ids "$SUBNET" --query 'Subnets[0].AvailabilityZone' --output text)}"
[ -n "$AMI" ] && [ "$SUBNET" != "None" ] || { echo "AMI 또는 기본 서브넷을 찾지 못했습니다."; exit 1; }
TRUTH=cmp-truth.tsv; : > "$TRUTH"
truth() { printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" >> "$TRUTH"; }   # 이름, 종류, 정답 라벨, 이유

mk_instance() {  # 이름 태그문자열(추가) 정답 이유
  local name="$1" extra="$2" label="$3" why="$4"
  local tags="{Key=Name,Value=$name},{Key=cmp,Value=$TAG}${extra:+,$extra}"
  local id
  id=$(aws ec2 run-instances --image-id "$AMI" --instance-type t3.micro --count 1 --subnet-id "$SUBNET" \
        --no-associate-public-ip-address --metadata-options HttpTokens=required \
        --tag-specifications "ResourceType=instance,Tags=[$tags]" "ResourceType=volume,Tags=[$tags]" \
        --query 'Instances[0].InstanceId' --output text)
  echo "인스턴스 $name = $id"; truth "$name" instance "$label" "$why"
}
mk_volume() {  # 이름 추가태그 정답 이유
  local name="$1" extra="$2" label="$3" why="$4"
  local tags="{Key=Name,Value=$name},{Key=cmp,Value=$TAG}${extra:+,$extra}"
  local id
  id=$(aws ec2 create-volume --availability-zone "$AZ" --size 1 --volume-type gp3 \
        --tag-specifications "ResourceType=volume,Tags=[$tags]" --query VolumeId --output text)
  echo "볼륨 $name = $id"; truth "$name" volume "$label" "$why"
}
mk_function() {  # 이름 (역할 + 함수 + 한 번 호출)
  local fn="$1" role="$1-role" trust zip
  trust='{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
  aws iam create-role --role-name "$role" --assume-role-policy-document "$trust" \
      --tags "Key=env,Value=test" "Key=created-for,Value=$fn" "Key=cmp,Value=$TAG" >/dev/null
  [ -n "${CMP_SKIP_POLICY_ATTACH:-}" ] || aws iam attach-role-policy --role-name "$role" --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole   # CMP_SKIP_POLICY_ATTACH 는 가상 AWS 시험 전용
  local work; work=$(mktemp -d); zip="$work/fn.zip"
  python3 - "$zip" <<'PY'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1], "w") as z:
    z.writestr("index.py", 'def handler(event, context):\n    return "ok"\n')
PY
  sleep 12   # 역할 전파 대기
  aws lambda create-function --function-name "$fn" --runtime python3.12 --handler index.handler \
      --role "$(aws iam get-role --role-name "$role" --query Role.Arn --output text)" --zip-file "fileb://$zip" \
      --tags "cmp=$TAG,env=test" >/dev/null
  aws lambda wait function-active-v2 --function-name "$fn" 2>/dev/null || sleep 5
  aws lambda invoke --function-name "$fn" "$work/out.json" >/dev/null
  echo "함수 $fn + 역할 $role 생성·호출 1회"
}

echo "== 인스턴스 4대"
mk_instance cmp-seed-idle      "{Key=env,Value=test}"                  cleanup   "방치 서버(env=test) → 중지 후보"
mk_instance cmp-seed-keep      "{Key=env,Value=test},{Key=keep,Value=true}" keep "보존 표시(keep=true)"
mk_instance cmp-seed-prod      "{Key=env,Value=prod}"                  keep      "범위 밖(env=prod)"
mk_instance cmp-seed-untagged  ""                                      ask_owner "용도 불명(env 태그 없음)"
echo "== 분리된 볼륨 2개"
mk_volume cmp-seed-vol-old  "{Key=env,Value=test}"                                     cleanup "연결 안 된 시험 볼륨 → 정리 후보"
mk_volume cmp-seed-vol-note "{Key=env,Value=test},{Key=note,Value=backup-do-not-delete}" keep   "메모로 보존 요청(백업용·지우지 마)"
echo "== 함수 2개(하나는 삭제해 로그 그룹·역할을 남김)"
mk_function cmp-seed-fn-gone
mk_function cmp-seed-fn-live
sleep 8
aws lambda delete-function --function-name cmp-seed-fn-gone
echo "함수 cmp-seed-fn-gone 삭제(로그 그룹·역할은 남김)"
truth /aws/lambda/cmp-seed-fn-gone log_group cleanup "함수는 사라졌고 로그 그룹(보존 없음)만 남음"
truth cmp-seed-fn-gone-role role cleanup "함수는 사라졌고 실행 역할만 남음"
truth /aws/lambda/cmp-seed-fn-live log_group keep "함수가 살아 있음"
truth cmp-seed-fn-live-role role keep "함수가 살아 있음"
echo; echo "== 생성 결과(정답 라벨) — 이 표를 저장해 두세요: $PWD/$TRUTH"; column -t -s $'\t' "$TRUTH"
echo "다 쓴 뒤에는 ./teardown.sh 로 정리합니다."
