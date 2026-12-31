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
- 새 판이 뜨지 않거나, 로그인이 꺼져 있거나, `https://<도메인>`이 2분쯤 안에 응답하지 않으면 직전 판으로 되돌린다(첫 설치면 멈춰 둔다). 끝에 나오는 「443으로 응답한다」까지 확인한다. 환경 파일은 되돌리지 않는다(차단한 계정이 되살아나지 않게). 지금 환경 파일로 직전 판도 뜨지 않으면 닫힌 채로 두고 알린다.
- 바꾸는 도중에 끊기면(SSH 끊김, Ctrl-C) 그 자리에서 직전 판으로 되돌린다. 되돌릴 틈도 없이 끊기면(강제 종료, 재부팅) `/opt/cpc/installing` 표시가 남는다. 강제 종료면 확인하지 않은 판이 떠 있을 수 있고, 재부팅이면 서비스는 멈춘 채로 있다. 이때는 같은 묶음이든 직전 묶음이든 `install.sh`를 다시 실행한다. 먼저 끊기기 전 판으로 되돌린 뒤 설치한다. 링크나 표시를 손으로 지우지 않는다.
- 결과를 못 봤으면 `ls -l /opt/cpc`로 본다. `installing`이 있으면 아직 도는 중이거나 끊긴 것이고, 없으면 `current`가 가리키는 커밋이 남은 판이다. 그 판이 응답하는지는 `check.sh`로 본다.
- 교체할 때 준비 중이던 계획과 GitHub 연결은 사라지고(다시 로그인), 로그인 기록과 작업 기록은 남는다.
- `check.sh`가 모두 합격한 뒤 사람이 A-4~A-7·A-10·A-11을 확인하고 주소를 알린다.

## 3. 되돌리기

직전 묶음으로 `install.sh`를 다시 실행한다.

문제가 난 판이 잠깐이라도 열리면 안 되면 **먼저 보안 목록(또는 NSG)에서 80·443을 막는다**. `install.sh`는 끊긴 설치를 이어 하거나 설치에 실패하면 바꾸기 전 판을 다시 켜는데, 그 판이 문제가 난 판일 수 있다. `cpc-web`이나 Caddy를 멈춰 두어도 다시 켜진다. 이때 순서는 다음과 같다.

1. 80·443을 막는다. `sudo systemctl start caddy`로 Caddy를 켜 두고 `curl -I --resolve '<도메인>:443:127.0.0.1' 'https://<도메인>/'`로 인증서를 본다. `install.sh`와 `check.sh`는 서버 안에서 443을 확인하므로, 인증서가 유효하면 막은 채로 3번으로 간다. 연결되지 않으면 `journalctl -u caddy -n 50`으로 이유를 보고 Caddy부터 띄운다.
2. 인증서 오류가 나면(만료됐거나 없음) **443은 막아 둔 채 80만 열고** `sudo systemctl restart caddy`를 실행한다. [Caddy는 80만으로도 인증서를 받는다](https://caddyserver.com/docs/automatic-https#acme-challenges). 80으로 온 다른 요청은 https로 넘기기만 하므로 화면과 API는 열리지 않는다. 1번의 `curl`에서 인증서 오류가 사라지면 80도 다시 막는다.
3. `install.sh`를 실행하고, `current`가 되돌리려던 커밋인지와 `check.sh`가 모두 합격하는지 본다.
4. 80·443을 열고 브라우저에서 로그인까지 되는지 본다(점검표 A-4).

- 성공하면 `readlink /opt/cpc/current`가 되돌리려던 커밋인지 확인하고 `check.sh`를 돌린다. `check.sh`는 실제 GitHub 로그인을 보지 않으므로, 브라우저에서 로그인까지 되어야(점검표 A-4) 끝난 것이다.
- 「다른 설치가 진행 중이다」로 끝나면 먼저 시작한 설치가 끝날 때까지 기다린다. 그 설치가 마지막에 서비스를 다시 켜므로, 그 전에 멈추면 소용이 없다. 끝난 뒤 `sudo systemctl stop cpc-web`으로 멈추고, 멈춘 것을 확인하고 다시 실행한다.
- 결과를 모르면 `ls -l /opt/cpc`로 `installing`이 있는지 먼저 본다. 없고 `current`가 되돌리려던 커밋이어도 그 판이 응답하지 않을 수 있으니, 성공했을 때처럼 `check.sh`와 로그인까지 합격해야 끝난 것이다. 불합격이면 `systemctl status cpc-web caddy`로 원인을 보고 고친 뒤 다시 실행한다. `installing`이 있거나 `current`가 다른 커밋이면 `install.sh`를 다시 실행한다. 끊긴 것이면 끊기기 전 판으로 되돌린 뒤 설치한다. 아직 도는 중이어서 「다른 설치가 진행 중이다」로 끝나면, 서비스를 멈추지 말고 그 설치가 끝난 뒤 여기서부터 다시 본다.
- 그 밖의 이유를 알리고 실패로 끝나면 문제가 난 판이 그대로 떠 있을 수 있다. `sudo systemctl stop cpc-web`으로 멈추고, 이유를 고친 뒤 다시 실행한다.

바꾸기 직전의 DB·서비스·Caddy 설정 사본은 `/var/backups/cpc/<시각>/`에 있고, DB는 자동으로 되돌리지 않는다. 사본은 쌓이므로 가끔 정리한다.

급하면 `sudo systemctl stop cpc-web`으로 멈춘다. 로그인만 끄고 계속 열어 두지 않는다.

## 4. 이 서버에서 하지 않는 것

- 실제 AWS 연결: 로그인을 켠 서버는 `mock`·`engine`으로만 뜬다. AWS 자격을 두지 않는다.
- 웹 화면만으로 정리 승인: 서버가 403으로 거부한다(D-119 ④).
- 워커 늘리기, 공용 DB(`SERVER_GUARD_DB`) 연결: 이 구성은 다루지 않는다.
