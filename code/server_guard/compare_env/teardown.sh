#!/usr/bin/env bash
# 비교 실험 시드 자원 정리 — AWS CloudShell(서울)에서 본인 콘솔 권한으로 실행한다.
# 지우는 대상은 (1) 태그 cmp=20261119 인 인스턴스·볼륨·스냅샷, (2) 이름이 cmp-seed- 로 시작하는 함수·역할, (3) 로그 그룹 /aws/lambda/cmp-seed-* 뿐이다.
# 먼저 목록을 보여 주고 'yes' 를 입력해야 지운다(./teardown.sh --yes 로 확인 생략).
set -euo pipefail
export AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-ap-northeast-2}"
[ "$AWS_DEFAULT_REGION" = "ap-northeast-2" ] || { echo "서울(ap-northeast-2)에서만 실행합니다."; exit 1; }
TAG=20261119
INST=$(aws ec2 describe-instances --filters "Name=tag:cmp,Values=$TAG" "Name=instance-state-name,Values=pending,running,stopping,stopped" --query 'Reservations[].Instances[].InstanceId' --output text)
SNAP=$(aws ec2 describe-snapshots --owner-ids self --filters "Name=tag:cmp,Values=$TAG" --query 'Snapshots[].SnapshotId' --output text)
VOL=$(aws ec2 describe-volumes --filters "Name=tag:cmp,Values=$TAG" --query 'Volumes[].VolumeId' --output text)
FUNC=$(aws lambda list-functions --query "Functions[?starts_with(FunctionName,'cmp-seed-')].FunctionName" --output text)
LOGS=$(aws logs describe-log-groups --log-group-name-prefix /aws/lambda/cmp-seed- --query 'logGroups[].logGroupName' --output text)
ROLES=$(aws iam list-roles --query "Roles[?starts_with(RoleName,'cmp-seed-')].RoleName" --output text)
echo "삭제 대상:"; echo " 인스턴스: ${INST:-없음}"; echo " 스냅샷:   ${SNAP:-없음}"; echo " 볼륨(남은 것): ${VOL:-없음}"
echo " 함수:     ${FUNC:-없음}"; echo " 로그 그룹: ${LOGS:-없음}"; echo " 역할:     ${ROLES:-없음}"
if [ "${1:-}" != "--yes" ]; then read -r -p "위 목록만 삭제합니다. 진행하려면 yes 입력: " ans; [ "$ans" = "yes" ] || { echo "취소"; exit 0; }; fi
[ -z "$INST" ] || { aws ec2 terminate-instances --instance-ids $INST >/dev/null; aws ec2 wait instance-terminated --instance-ids $INST; echo "인스턴스 종료 완료"; }
for f in $FUNC; do aws lambda delete-function --function-name "$f"; done
for l in $LOGS; do aws logs delete-log-group --log-group-name "$l"; done
for r in $ROLES; do
  for p in $(aws iam list-attached-role-policies --role-name "$r" --query 'AttachedPolicies[].PolicyArn' --output text); do aws iam detach-role-policy --role-name "$r" --policy-arn "$p"; done
  aws iam delete-role --role-name "$r"
done
for s in $SNAP; do aws ec2 delete-snapshot --snapshot-id "$s"; done
sleep 5
VOL=$(aws ec2 describe-volumes --filters "Name=tag:cmp,Values=$TAG" "Name=status,Values=available" --query 'Volumes[].VolumeId' --output text)
for v in $VOL; do aws ec2 delete-volume --volume-id "$v"; done
echo "== 확인(모두 비어 있어야 정상)"
aws ec2 describe-instances --filters "Name=tag:cmp,Values=$TAG" "Name=instance-state-name,Values=pending,running,stopping,stopped" --query 'length(Reservations)'
aws ec2 describe-volumes --filters "Name=tag:cmp,Values=$TAG" --query 'length(Volumes)'
aws lambda list-functions --query "length(Functions[?starts_with(FunctionName,'cmp-seed-')])"
aws logs describe-log-groups --log-group-name-prefix /aws/lambda/cmp-seed- --query 'length(logGroups)'
aws iam list-roles --query "length(Roles[?starts_with(RoleName,'cmp-seed-')])"
