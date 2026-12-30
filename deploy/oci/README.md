# OCI 서버에 CPC 웹 올리기

브라우저 → Caddy(443) → `/`는 빌드한 화면, `/api/*`는 `127.0.0.1:8000`의 API(워커 1개) → SQLite `/var/lib/cpc/web.db`.
무엇을 왜 확인하는지는 [배포·접속 확인 점검표](../../docs/05_execution/배포-접속-확인-점검표-20261219.md)에 있다. 도메인·주소·비밀값은 이 저장소에 적지 않는다.

## 1. 한 번만 하는 준비 (소유자)

1. **네트워크**: 인스턴스의 보안 목록(또는 NSG)에서 443과 80을 열고, 22는 본인 주소만 연다. 8000은 열지 않는다. 인스턴스 안의 방화벽도 80·443을 막고 있지 않은지 본다.
2. **도메인**: A 레코드를 인스턴스 공인 주소로 둔다. Caddy가 인증서를 받으려면 80·443이 밖에서 닿아야 한다.
3. **서버 패키지**: Python 3.12(`venv` 포함), `curl`, [Caddy 공식 패키지](https://caddyserver.com/docs/install)(`caddy` 계정과 서비스가 함께 생긴다). Oracle Linux처럼 SELinux가 켜져 있으면 Caddy가 8000번으로 넘기지 못할 수 있다. 그때는 `sudo setsebool -P httpd_can_network_connect 1`을 쓴다 ⬜(실제 서버에서 확인하지 않음).
4. **GitHub 앱**: 서버용을 따로 만들고 Callback URL을 `https://<도메인>/api/auth/callback`으로 둔다.
5. **환경 파일**: 서버에서 아래를 실행하고, 비어 있는 네 값을 편집기로 채운다. 비밀값을 명령줄에 쓰지 않는다.

```bash
sudo install -d -m 0755 /etc/cpc
sudo install -m 0600 -o root -g root web.env.example /etc/cpc/web.env
sudoedit /etc/cpc/web.env
```

## 2. 올리기

개발 컴퓨터(저장소 폴더)에서 묶음을 만든다. `main`에 있는 커밋만 받고, 화면 시험이 실패하면 멈춘다.

```bash
git fetch origin
bash deploy/oci/package.sh origin/main "${HOME}/cpc-release"
```

나온 `cpc-….tar.gz`와 `cpc-….tar.gz.sha256`, `deploy/oci/install.sh`를 서버로 옮기고(처음이면 `web.env.example`도), 서버에서 실행한다. SSH가 끊겨도 설치가 이어지도록 `tmux` 안에서 한다.

```bash
sudo bash install.sh cpc-….tar.gz <도메인>
sudo bash /opt/cpc/current/deploy/check.sh <도메인>
```

- `install.sh`는 해시·패키지·Caddy 설정을 확인하고, 실제 환경 파일로 새 판을 한 번 불러와 본 뒤에만 서비스를 멈춘다. 동시에 두 번 돌지 않는다.
- 새 판이 뜨지 않거나 로그인이 꺼져 있으면 직전 판으로 되돌린다. 끝에 나오는 「443으로 응답한다」까지 확인한다. 환경 파일은 되돌리지 않는다(차단한 계정이 되살아나지 않게). 지금 환경 파일로 직전 판도 뜨지 않으면 닫힌 채로 두고 알린다.
- 설치 도중 끊기면(SSH 끊김, 강제 종료) 자동으로 되돌리지 않는다. 아래 「설치 도중 끊겼을 때」를 따른다.
- 교체할 때 준비 중이던 계획과 GitHub 연결은 사라지고(다시 로그인), 로그인 기록과 작업 기록은 남는다.
- `check.sh`가 모두 합격한 뒤 사람이 A-4~A-7·A-10·A-11을 확인하고 주소를 알린다.

### 설치 도중 끊겼을 때

아래에서 「확인된 커밋」은 이번 설치 전에 `check.sh`까지 합격한 커밋이다. 다른 터미널에서 이미 시작한 설치가 있으면 그 결과부터 본다. 끝날 때까지 새 설치를 시작하지 않는다.

1. `tmux`에 다시 붙어 결과를 본다. 아직 돌고 있으면 기다린다. 끝났으면 어떤 판이 남았는지 본다.

```bash
seen=$(readlink /opt/cpc/current); echo "${seen}"; systemctl is-active cpc-web
```

2. **이번에 실행한 설치**에서 「설치했다: <커밋>」이 나왔고, 그 커밋과 위에 나온 커밋이 모두 올리려던 커밋이면 성공이다. 되돌리지 말고 `check.sh`를 돌린다.
3. 성공이 아니면 남은 판에 따라 나눈다.
   - **확인된 커밋이고 `active`**: 바꾸기 전에 멈췄거나(「멈춤: …」) 스크립트가 되돌린 것이다. 서비스를 내리지 않는다. 「응답하지 않는다」가 나왔으면 `systemctl status cpc-web caddy`를 본다. 나온 이유를 고치고 다시 설치한다.
   - **확인된 커밋인데 `active`가 아님**: 확인된 커밋의 묶음으로 `install.sh`를 실행한다.
   - **다른 커밋이거나 비어 있음**: 확인을 마치지 않은 판이다. 그대로 다시 설치하면 그 판이 되돌릴 대상이 되어, 실패했을 때 다시 켜진다. 같은 터미널에서 아래 명령으로 서비스를 멈추고 링크를 지운 뒤, 확인된 커밋의 묶음으로 `install.sh`를 실행한다. 첫 설치라 확인된 커밋이 없으면 같은 묶음을 쓴다. 실패하면 서비스는 멈춘 채로 남으니, 이유를 고치고 다시 실행한다.

```bash
sudo flock -n /run/cpc-install.lock sh -c '
  [ "$(readlink /opt/cpc/current)" = "$1" ] || exit 1
  [ ! -e /etc/systemd/system/cpc-web.service ] || systemctl stop cpc-web || exit 1
  rm -f /opt/cpc/current' _ "${seen}" || echo "바꾸지 않았다 — 1번부터 다시 본다"
```

이 명령은 다른 설치가 돌고 있거나, 1번에서 본 뒤 판이 바뀌었거나, 서비스를 멈추지 못하면 링크를 지우지 않는다.

4. 설치가 성공하면 `readlink /opt/cpc/current`가 설치하려던 커밋인지 보고 `check.sh`를 돌린다.

## 3. 되돌리기

직전 묶음으로 `install.sh`를 다시 실행한다.

- 성공하면 `readlink /opt/cpc/current`가 되돌리려던 커밋인지 확인하고 `check.sh`를 돌린다.
- 「다른 설치가 진행 중이다」로 끝나면 먼저 시작한 설치가 끝날 때까지 기다린다. 그 설치가 마지막에 서비스를 다시 켜므로, 그 전에 멈추면 소용이 없다. 끝난 뒤 `sudo systemctl stop cpc-web`으로 멈추고, 멈춘 것을 확인하고 다시 실행한다.
- 그 밖의 이유로 실패하면 문제가 난 판이 그대로 떠 있을 수 있다. `sudo systemctl stop cpc-web`으로 멈추고, 이유를 고친 뒤 다시 실행한다.

바꾸기 직전의 DB·서비스·Caddy 설정 사본은 `/var/backups/cpc/<시각>/`에 있고, DB는 자동으로 되돌리지 않는다. 사본은 쌓이므로 가끔 정리한다.

급하면 `sudo systemctl stop cpc-web`으로 멈춘다. 로그인만 끄고 계속 열어 두지 않는다.

## 4. 이 서버에서 하지 않는 것

- 실제 AWS 연결: 로그인을 켠 서버는 `mock`·`engine`으로만 뜬다. AWS 자격을 두지 않는다.
- 웹 화면만으로 정리 승인: 서버가 403으로 거부한다(D-119 ④).
- 워커 늘리기, 공용 DB(`SERVER_GUARD_DB`) 연결: 이 구성은 다루지 않는다.
