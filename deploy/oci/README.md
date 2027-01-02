# OCI 서버에 CPC 웹 올리기

브라우저 → Caddy(443) → `/`는 빌드한 화면, `/api/*`는 `127.0.0.1:8000`의 API(워커 1개) → SQLite `/var/lib/cpc/web.db`(공용 DB로 켜면 MySQL, 5절).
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
- 워커 늘리기: 이 구성은 다루지 않는다.

## 5. 공용 DB(MySQL)로 바꾸기

환경 파일에 `SERVER_GUARD_DB` 줄이 있을 때만 MySQL을 쓴다. 없으면 SQLite로 켜진다. 언제, 어떤 기준으로 바꾸는지는 [D-153](../../docs/01_canonical/결정-기록.md)에 있다. 실제 OCI의 MySQL에서는 아직 해 보지 않았다 ⬜.

### 준비

- **빈 DB와 전용 계정**: 그 DB 하나에만 권한이 있는 계정을 쓴다. 관리자 계정을 쓰지 않는다.
- **인증서**: MySQL의 CA 인증서를 `/etc/cpc/mysql-ca.pem`에 소유자 root, 권한 0644로 둔다. 서버 이름까지 확인하므로, 주소의 `<호스트>`는 인증서에 적힌 이름이어야 한다. 맞지 않으면 접속을 거부하며, 이 확인은 끄지 않는다.
- **인증서의 이름**: 2027-01-02(토)에 만든 무료 DB(26.10.0, 기본 인증서인 Service defined)의 인증서에는 접속 주소의 이름이 없고 `MySQL_Endpoint_Server`라는 이름 하나만 있었다 ✅. 다른 DB도 같은지는 모르므로 아래 1번에서 먼저 확인한다. 접속 주소가 들어 있으면 2번의 이름을 그 주소로 바꿔 확인하고, 3번은 하지 않는다. 이 이름만 있으면 웹 서버에 이름을 적고 `SERVER_GUARD_DB`의 `<호스트>`에도 쓴다. 이름과 CA 확인은 그대로 켜 둔다. 같은 이름만 적힌 시험용 인증서로는 이 이름이 통과하고 다른 CA의 인증서는 거부됐다 ✅. 실제 DB에 로그인하는 것은 아직 해 보지 않았다 ⬜.

  ```bash
  IP='<OCI 콘솔의 DB 상세 화면에 나온 내부 IP>'; W=$(mktemp -d); CA=/etc/cpc/mysql-ca.pem
  fp() { sudo openssl x509 -in "$1" -noout -fingerprint -sha256 | cut -d= -f2; }
  # 1. 인증서 두 장(서버, CA)을 임시 폴더에 받아 이름, 날짜, CA의 지문을 본다. 아직 저장하지 않는다
  openssl s_client -starttls mysql -connect "$IP:3306" -showcerts </dev/null 2>/dev/null > "$W/all"
  awk -v w="$W" '/BEGIN CERTIFICATE/{n++; p=1} p{print > (w "/" n)} /END CERTIFICATE/{p=0}' "$W/all"
  openssl x509 -in "$W/1" -noout -subject -ext subjectAltName -dates
  openssl x509 -in "$W/2" -noout -subject -dates
  echo "받은 CA의 지문: $(fp "$W/2")"
  if sudo test -e "$CA"; then echo "저장된 CA의 지문: $(fp "$CA")"; fi
  ```

  **여기서 멈추고 로그인한 OCI 콘솔과 대조한다.** 하나라도 맞지 않으면 저장하지 않는다. 까닭을 콘솔에서 찾지 못하면 아래의 직접 만든 인증서를 쓰고, 그것도 안 되면 SQLite를 그대로 쓴다.

  - DB 상세 화면의 상태가 Active이고 내부 IP가 위에 넣은 값 그대로다.
  - **처음 저장할 때**: CA의 시작 시각(`notBefore`, UTC)이 콘솔에 나온 이 DB의 생성 시각과 비슷하다. 2027-01-02(토)에 만든 DB는 생성 시각이 11:56:46, CA의 만료 시각이 2030-01-01 12:05:41이었다(모두 UTC) ✅. 시작 시각은 아직 보지 않았다 ⬜.
  - **저장된 CA가 있을 때**: 지문이 같다. 다르면 DB를 다시 만들었거나 OCI가 인증서를 바꾼 것을 콘솔에서 확인하고, CA의 시작 시각을 그 일이 있었던 시각과 견준 뒤에만 `REPLACE=예`로 바꾼다. 이때는 DB의 생성 시각과 견주지 않는다.

  ```bash
  # 2. 대조를 마친 지문을 직접 넣는다. 지문, 이름, CA가 모두 맞을 때만 저장하고, 아니면 있던 파일을 그대로 둔다
  SEEN='<대조를 마친, 받은 CA의 지문>'; REPLACE=아니오
  if [ "$(fp "$W/2")" != "$SEEN" ]; then echo "멈춤: 넣은 지문이 받은 CA와 다르다"
  elif sudo test -e "$CA" && [ "$(fp "$CA")" != "$SEEN" ] && [ "$REPLACE" != 예 ]; then echo "멈춤: 저장된 CA와 다르다"
  elif openssl x509 -in "$W/2" -noout -ext basicConstraints | grep -q 'CA:TRUE' &&
       openssl x509 -in "$W/1" -noout -checkhost mysql_endpoint_server | grep -q 'does match' &&
       openssl verify -CAfile "$W/2" "$W/1"; then
    sudo install -D -b -o root -g root -m 0644 "$W/2" "$CA" && echo "저장함"
  else echo "멈춤: 인증서가 맞지 않아 CA 파일을 바꾸지 않았다"; fi
  ```

  「저장함」이 나왔을 때만 이어서 한다.

  ```bash
  # 3. 인증서의 이름이 DB를 가리키게 한다
  sudo sed -i '/ mysql_endpoint_server$/d' /etc/hosts
  echo "$IP mysql_endpoint_server" | sudo tee -a /etc/hosts
  ```

  `/etc/hosts`에 더해지는 줄은 `<DB의 내부 IP> mysql_endpoint_server`이다. 환경 파일의 DB 주소에도 IP가 아니라 이 이름을 쓴다.

  - **CA 파일에는 이 DB에서 받은 CA 하나만 넣는다.** 인증서의 이름이 흔해서, 우리 DB가 맞는지는 이름이 아니라 CA로 가려진다. 기본 인증서의 CA는 OCI CLI의 DB 조회 결과에 나오지 않아(✅ 2027-01-02) 접속해서 받는다. 그래서 접속과 따로인 콘솔의 값으로 대조하고, **IP도 콘솔에서 확인한 값만 쓴다.** DNS로 찾은 값이나 다른 사람이 알려 준 값은 쓰지 않는다.
  - **이 대조의 한계**: 주소를 잘못 넣었거나 DB가 바뀌어 다른 서버의 CA를 받는 일을 거르려는 것이다. 비공개 서브넷 안에서 같은 IP로 답하면서 이름과 시각까지 맞춘 가짜 인증서는 가려내지 못한다. 그것까지 막아야 하면 아래의 직접 만든 인증서를 쓴다.
  - **저장한 CA의 지문을 적어 둔다.** 이 CA가 DB마다 따로 만들어지는지와 나중에 바뀌는지는 OCI 문서에서 확인하지 못했다 ⬜.
  - **전환하기 전에 한 번 재부팅해 그 줄이 남는지 본다** ⬜. 줄이 사라지면 웹이 DB에 접속하지 못해 로그인이 막힌다. 재부팅 뒤 아래에서 첫 명령이 DB의 내부 IP를 보여 주면 된다.

    ```bash
    getent hosts mysql_endpoint_server
    sudo grep -rn manage_etc_hosts /etc/cloud/cloud.cfg /etc/cloud/cloud.cfg.d/
    ```

    둘째 명령에 `manage_etc_hosts: true`가 나오면 [부팅할 때마다 `/etc/hosts`가 새로 만들어진다](https://docs.cloud-init.io/en/latest/reference/modules.html). 그때는 그 파일의 머리말이 알려 주는 틀(`/etc/cloud/templates/` 아래)에도 같은 줄을 적고 다시 재부팅해 본다. 아무것도 나오지 않거나 `false`이면 cloud-init은 이 파일을 건드리지 않는다.
  - **DB를 다시 만들었거나 인증서 오류로 접속이 거부되면** IP와 CA가 바뀌었을 수 있다. 콘솔에서 IP를 다시 확인하고 1번부터 한다. 틀에도 적었으면 틀의 줄도 고친다. `install -b`가 바로 전 CA 파일을 `/etc/cpc/mysql-ca.pem~`로 남긴다.
  - **OpenSSL을 4로 올리기 전에는 다시 확인한다.** 서버와 같은 Ubuntu 24.04(OpenSSL 3.0.13)에서는 이 이름이 통과하지만, OpenSSL 4.1.1에서는 같은 이름의 시험용 인증서에 `openssl verify -CAfile <CA> -verify_hostname mysql_endpoint_server <서버 인증서>`를 실행하면 `error 62 at 0 depth lookup: hostname mismatch`로 거부됐다 ✅.
- **위 방법이 안 되거나 대조가 맞지 않으면**: 직접 만든 인증서(User defined)로 바꾼다. OCI Certificates에 인증서를 등록하고 DB가 읽을 권한을 줘야 하며, [바꾸면 DB가 다시 시작된다](https://docs.oracle.com/en-us/iaas/mysql-database/doc/updating-security-certificate.html). 무료 DB에서 바꿀 수 있는지는 확인하지 못했다 ⬜.
- **판**: 바꿀 판을 먼저 **SQLite 설정 그대로** 설치하고 2절의 확인을 마친다. 이 기능이 들어가기 전의 판에는 MySQL 접속 패키지가 없다.
- **확인에 쓸 기록**: 확인할 사람이 로그인해 작업 기록을 한 건 만들어 둔다.

### 바꾸는 순서

1번부터 6번이 끝날 때까지 다른 사람은 서버를 쓸 수 없다.

1. 서비스를 멈추고 **부팅 때 자동으로 켜지는 것도 끈 뒤** 웹 DB의 사본을 남긴다. 도중에 서버가 재부팅돼도 웹은 꺼진 채 남는다. 재부팅됐으면 하던 단계부터 이어서 한다(`move` 도중이었으면 DB를 비우고 3번부터).

   ```bash
   sudo systemctl disable --now cpc-web
   sudo install -d -m 0700 /var/backups/cpc
   sudo cp -p /var/lib/cpc/web.db "/var/backups/cpc/web-$(date -u +%Y%m%dT%H%M%SZ).db"
   ```

2. `sudoedit /etc/cpc/web.env`로 `SERVER_GUARD_DB` 줄을 채우고, 허용 목록(`SERVER_GUARD_ALLOWED_GITHUB_IDS`)에는 확인할 사람만 남긴다. 원래 목록은 따로 적어 둔다.
3. 옮기고 비교한다. `compare`가 「다른 행 0개」로 끝나야 한다. `move`가 도중에 실패했거나 다시 하려면 DB를 비우고 처음부터 한다.

   ```bash
   sudo bash /opt/cpc/current/deploy/db.sh move
   sudo bash /opt/cpc/current/deploy/db.sh compare
   ```

4. `sudo systemctl start cpc-web`으로 켜고 `check.sh`를 돌린다.
5. 사람이 확인한다: 허용한 계정으로 로그인된다 · 바꾸기 전에 만든 작업 기록이 열린다 · 허용 밖 계정은 거부된다 · `sudo systemctl restart cpc-web` 뒤에도 로그인이 남는다 · 서버에서 MySQL로 가는 연결을 막으면 로그인이 거부되고, 다시 열면 된다.
6. 팀원에게 여는 조건은 [D-153](../../docs/01_canonical/결정-기록.md) ③의 ㉠~㉤을 **01-06(수) 18시까지 모두** 확인한 것이다: ㉠ 웹 전환 PR 3개와 배포 설정 PR 병합 ㉡ 허용 계정 로그인, 허용 밖 거부, 재시작 뒤 로그인 유지 ㉢ 연결이 끊기면 로그인 거부 ㉣ SQLite로 되돌려 보기(이 순서를 시작하기 전에 한 번 해 둔다) ㉤ 옮기기·비교와 바꾸기 전 작업 기록 열기. 모두 맞으면 통과로 적고 확인한 커밋(`cat /opt/cpc/current/RELEASE`)을 함께 남긴 뒤, **그날 안에** 허용 목록을 되돌리고 `sudo systemctl enable cpc-web && sudo systemctl restart cpc-web`을 실행한다. 하나라도 확인하지 못했거나 그날 안에 열 수 없으면 팀원에게 열지 않고 아래 「SQLite로 되돌리기」를 한다.

### SQLite로 되돌리기

1. `sudo systemctl disable --now cpc-web`
2. 환경 파일에서 `SERVER_GUARD_DB` 줄을 지우고 허용 목록을 되돌린다. 차단한 사람은 다시 넣지 않는다.
3. `sudo systemctl enable --now cpc-web` 뒤 `check.sh`를 돌리고 로그인해 본다.

모두 다시 로그인해야 하고, MySQL에서 만든 계획과 작업 기록은 보이지 않는다. MySQL 접속 패키지가 없는 이전 판으로 되돌릴 때도 `SERVER_GUARD_DB` 줄부터 지운다. 남아 있으면 그 판이 켜지지 않고, `install.sh`는 환경 파일을 되돌리지 않는다.

**되돌리는 연습을 했으면** 실제로 바꿀 때는 빈 DB를 새로 준비해 「바꾸는 순서」를 처음부터 한다.

이미 쓰던 MySQL로 돌아갈 때는 `sudo systemctl disable --now cpc-web`으로 멈춘 채 `SERVER_GUARD_DB` 줄을 다시 넣고 아래를 실행한 뒤 `sudo systemctl enable --now cpc-web`으로 켠다. 되돌린 동안 생긴 계획이 없어도 실행한다(그사이 차단한 사람의 옛 세션을 지운다).

```bash
sudo bash /opt/cpc/current/deploy/db.sh add-plans      # "sessions_cleared": true 가 나와야 한다
sudo bash /opt/cpc/current/deploy/db.sh check
```

`check`에 작업 기록이 남았다고 나오면 SQLite로 켠 동안 생긴 기록이다. MySQL로 켜면 화면에 보이지 않고 `web.db`에는 그대로 있다.

### 바꾼 뒤 새 판 설치

`install.sh`는 서비스를 멈추기 전에 MySQL에 접속되는지, 로그인과 작업 기록의 표에 쓸 권한이 있는지(행은 바꾸지 않는다), 기관 연결 등록을 켰으면 그 설정 파일을 읽을 수 있는지, `web.db`에 옮기지 않은 것이 남았는지를 확인한다. 데이터는 바꾸지 않는다. 새 판을 켠 뒤에는 로그인 시작이 302인지도 보고, 아니면 직전 판으로 되돌린다. 환경 파일과 DB는 되돌리지 않으므로, 원인이 DB 쪽이면 직전 판에서도 로그인이 되지 않을 수 있다. 그때는 「SQLite로 되돌리기」를 한다. 설치 전 확인에서 하나라도 걸리면 서비스를 그대로 두고 끝난다. 남은 것이 작업 기록이나 운영 변경 알림뿐이고 보이지 않아도 되면 `sudo CPC_LEAVE_RECORDS=1 bash install.sh …`로 설치한다. 계획이 남았으면 이 방법으로도 넘어가지 않는다.

`/var/backups/cpc/`에는 MySQL의 사본이 들어가지 않는다. MySQL의 백업은 따로 한다.
