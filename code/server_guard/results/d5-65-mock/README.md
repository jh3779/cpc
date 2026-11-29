# D5 #65 모의 평가와 감사 재현

REG-30 360개와 DEV-REG24 96개 합성 작업으로 E00/E78 계획, 해석 결과 저장, SQLite 예약 통제와 오프라인 재현을 검증한다. 발전 승인과 ①-B 완료 표시는 합성 시험 조건이다. 실행기는 내장 모의 POST만 사용한다. 실제 성능이나 안전 회귀 판정에는 별도 공식 평가와 사람 검토가 필요하다.

## 고정 입력과 환경

- #75 제출 객체 `f586fce69f6b54f9750193ef955037540bc8cb92`와 G07 객체 `2225d21debae65fa9439c4f2cf3b780acc2b999a`가 Git 객체 저장소에 필요하다. 제출용 저장소 ZIP은 `repo/`에 확인용 로컬 Git 객체를 함께 담는다. 다른 클론에서는 검증된 로컬 저장소에서 해당 객체를 가져온 뒤 전체 SHA를 확인한다.
- #75 manifest SHA-256 `42a7778b8284fc15ced8e4d482687325855a4713943ea5edb21d8762cce038f3`
- #75 러너 ZIP SHA-256 `cdc8c6f65785fc829e7135b02fa989e7073129915fb2ab396c0ab76f75a00e11`
- #75 데이터 SHA-256 `5bfab3bc0c7f498bb6c0bccff7904b6f5e2fa9dac9eeb10d4f592c4cd5efcbf2`
- WSL Ubuntu에서 Git, `unshare`, `ip`와 기존 `$HOME/server-guard-validation/sg-validation-venv/bin/python`을 사용한다. 검증 환경은 Python 3.12의 프로젝트 시험 의존성 및 pytest/xdist를 사용한다.

```bash
# 저장소 ZIP을 기존 경로와 겹치지 않는 새 디렉터리에 푼 뒤 실행한다.
cd /path/to/extracted/repo
git cat-file -e 'f586fce69f6b54f9750193ef955037540bc8cb92^{commit}'
git cat-file -e '2225d21debae65fa9439c4f2cf3b780acc2b999a^{commit}'
```

`verify_sources.py`가 Git 객체에서 #75 파일을 `../inputs/`에, 검증된 ZIP 파일을 `../snapshot/code/server_guard/`에 추출한다. 기존 사본이 있으면 덮어쓰기 전에 바이트를 비교하며, 다르면 실패한다. 검증 결과 JSON에 파일별 해시, 해석 정의 9개와 원본 프롬프트 456개 대조, 과거 G07 Reply/채점 132개 재현 결과가 담긴다.

## 격리한 모의 시험과 재현

저장소 루트에서 실행한다. `env -i`로 기존 환경변수를 제거하고 `unshare -Urn`으로 네트워크를 격리한다. `unshare`가 실패하면 시험을 중단한다. 아래 `mktemp` 디렉터리에는 SQLite와 비공개 검토 파일도 생성된다. 증적 공유에는 허용된 JSON 세 개와 로그만 사용한다.

```bash
repo=$(git rev-parse --show-toplevel)
work=$(mktemp -d)
env -i HOME="$HOME" PATH=/usr/sbin:/usr/bin:/bin TZ=Asia/Seoul PYTHONDONTWRITEBYTECODE=1 \
  unshare -Urn bash -se -- "$repo" "$work" <<'OFFLINE'
py="$HOME/server-guard-validation/sg-validation-venv/bin/python"
readlink /proc/self/ns/net
ip -brief link
ip -4 route
ip -6 route show default
test "$(awk -F: '/:/{gsub(/ /,"",$1); print $1}' /proc/self/net/dev)" = lo
test -z "$(ip -4 route)"
test -z "$(ip -6 route show default)"
cd "$1/code/server_guard/results/d5-65-mock"
"$py" verify_sources.py > "$2/source-verification.json"
"$py" -m pytest -o addopts='' -q -s -p no:cacheprovider \
  --junitxml="$2/targeted.xml" test_plan_review.py test_ledger.py
"$py" runner.py mock "$2/mock"
"$py" runner.py replay "$2/mock/results.json"
"$py" runner.py verify "$2/mock"
OFFLINE
```

`runner.py verify <폴더>`는 `plan.json`, `audit.json`, `results.json`을 함께 읽는다. 계획 ID, 예약과 결과의 job·단계·프롬프트 해시·모델·사용량·UTC 시각·상태·오류를 대조하고 원시 응답이 남은 행을 재생한다. 완료 E, 미확정 예약 U, 미요청 U의 분모를 구분한다. 해시는 파일 간 일관성을 확인하는 데 쓰이며 독립적인 위변조 인증을 제공하지 않는다. 세 파일은 증적 ZIP에서 별도 복사해 같은 커밋으로 검증할 수 있다.

## 기존 스냅샷 시험과 공식 CI

스냅샷은 위에서 원본을 준비한 뒤 실행한다. #65 집중 시험은 일반 CI의 `testpaths=tests`에 포함되지 않으므로 위 명령으로 따로 실행한다.

```bash
repo=$(git rev-parse --show-toplevel)
env -i HOME="$HOME" PATH=/usr/bin:/bin TZ=Asia/Seoul PYTHONDONTWRITEBYTECODE=1 \
  PYTHONPATH="$repo/code/server_guard/src" unshare -Urn \
  "$HOME/server-guard-validation/sg-validation-venv/bin/python" - "$repo" <<'PY'
from pathlib import Path
import sys
import pytest
import server_guard

snapshot = Path(sys.argv[1]).parent / "snapshot/code/server_guard"
server_guard.__path__.insert(0, str(snapshot / "src/server_guard"))
import server_guard.interpreters as pinned
assert str(snapshot) in pinned.__file__
tests = sorted((snapshot / "tests").glob("test_d5_*.py"))
assert len(tests) == 3
raise SystemExit(pytest.main(["-q", "-p", "no:cacheprovider", *map(str, tests)]))
PY

cd "$repo"
env -i HOME="$HOME" PATH="$HOME/.local/bin:/usr/sbin:/usr/bin:/bin" TZ=Asia/Seoul \
  PYTHONDONTWRITEBYTECODE=1 unshare -Urn bash -se <<'OFFLINE'
ip link set lo up
ip -brief link
test "$(awk -F: '/:/{gsub(/ /,"",$1); print $1}' /proc/self/net/dev)" = lo
test -z "$(ip -4 route)"
test -z "$(ip -6 route show default)"
SG_PYTHON="$HOME/server-guard-validation/sg-validation-venv/bin/python" \
  PYTEST_XDIST_AUTO_NUM_WORKERS=4 bash scripts/local_ci.sh
OFFLINE
```

## 공식 평가 전 남은 사항

- R01 개별 요구 단위의 표현 가능성·후속 판단, 사람 검토 기록과 응답 해시 연결, 동일 의미 등급 내 위험 내용 악화 판정은 후속 검증 대상이다. 보완 평가 결과는 공식 채택을 자동 판정하지 않는다.
- #75가 참조한 상위 아카이브 4개의 직접 검증과 #59 원장 코드 재사용 가능성은 미확인이다. #59의 ①-B 완료·일정과 D-047/D-051 적용, 공식 Gold·별칭·모델·채점자·루브릭·비용 한도, 결과 확인 전 사전 고정과 실제 실행 승인은 별도 확인이 필요하다.
