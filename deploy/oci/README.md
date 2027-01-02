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
- **인증서**: 우리가 만든 CA로 서명한 인증서를 DB에 넣고, 그 CA를 웹 서버의 `/etc/cpc/mysql-ca.pem`에 소유자 root, 권한 0644로 둔다. 서버 이름까지 확인하므로, 주소의 `<호스트>`에는 인증서에 적은 DB의 접속 주소를 쓴다. 맞지 않으면 접속을 거부하며, 이 확인은 끄지 않는다.
  - **왜 직접 만드나**: 2027-01-02(토)에 만든 무료 DB(26.10.0)의 기본 인증서(Service defined)에는 접속 주소가 없고 `MySQL_Endpoint_Server`라는 이름만 있었다 ✅. CA도 DB에 접속해야만 받을 수 있어, 받은 것이 우리 DB의 CA인지 따로 대조할 값이 없다. 직접 만들면 접속하기 전부터 CA를 안다.
  - **확인한 것**: 무료 DB에서도 바꿀 수 있었고 약 2분 걸렸다 ✅. 웹 서버에서 새 CA와 접속 주소로 확인하면 통과하고, 다른 이름으로 확인하면 거부됐다 ✅(모두 2027-01-02). 이 인증서로 실제 DB에 로그인하는 것은 아직 해 보지 않았다 ⬜.

  **1. 인증서를 만든다(자기 컴퓨터).** 유효 기간은 1년이다. CA의 개인 키는 만든 자리에서 지워, 아무도 이 CA로 인증서를 더 만들 수 없게 한다.

  ```bash
  H='<DB 상세 화면에 나온 접속 주소(호스트 이름)>'; umask 077; W=$(mktemp -d); cd "$W"
  printf '%s\n' '[req]' 'distinguished_name=dn' 'prompt=no' '[dn]' 'CN=CPC DB CA' \
    '[ca]' 'basicConstraints=critical,CA:TRUE,pathlen:0' 'keyUsage=critical,keyCertSign,cRLSign' 'subjectKeyIdentifier=hash' \
    '[db]' 'basicConstraints=critical,CA:FALSE' 'keyUsage=critical,digitalSignature,keyEncipherment' 'extendedKeyUsage=serverAuth' \
    "subjectAltName=DNS:$H" 'subjectKeyIdentifier=hash' 'authorityKeyIdentifier=keyid' > c.cnf
  openssl req -x509 -newkey rsa:4096 -nodes -sha256 -days 365 -config c.cnf -extensions ca -keyout ca.key -out ca.pem
  openssl req -new -newkey rsa:2048 -nodes -sha256 -config c.cnf -subj "/CN=$H" -keyout db.key -out db.csr
  openssl x509 -req -sha256 -days 365 -in db.csr -CA ca.pem -CAkey ca.key -set_serial "0x$(openssl rand -hex 15)" \
    -extfile c.cnf -extensions db -out db.pem
  rm ca.key; openssl verify -CAfile ca.pem db.pem && openssl x509 -in ca.pem -noout -enddate -fingerprint -sha256; pwd
  ```

  `db.pem: OK`가 나와야 한다. CA의 만료일과 지문, 마지막 줄의 폴더 경로를 적어 둔다.

  **2. OCI에 등록하고 DB에 넣는다.** 같은 터미널에서 이어서 한다. OCI CLI에 로그인돼 있어야 한다. 개인 키가 명령줄에 남지 않도록 파일로 넘긴다.

  ```bash
  C='<구획 OCID>' python3 -c 'import json, os
  r = lambda n: open(n).read()
  json.dump({"compartmentId": os.environ["C"], "certificatePem": r("db.pem"), "certChainPem": r("ca.pem"), "privateKeyPem": r("db.key")}, open("in.json", "w"))'
  oci certs-mgmt certificate create-by-importing-config --name "cpc-db-$(date +%Y%m%d-%H%M%S)" --from-json file://in.json \
    --wait-for-state ACTIVE --wait-for-state FAILED --query 'data.[id,"lifecycle-state"]' && rm db.key in.json
  ```

  `ACTIVE`가 나오면 DB의 개인 키는 OCI 인증서 서비스에만 남는다. `FAILED`가 나오면 1번부터 다시 한다. 결과를 못 보고 끊겼으면 콘솔의 인증서 목록부터 본다. 방금 등록한 것이 아직 만들어지는 중이면 `ACTIVE`나 `FAILED`로 바뀔 때까지 기다린다. `ACTIVE`면 그것을 쓰고, `FAILED`거나 목록에 없으면 1번부터 다시 한다. **어느 쪽이든 먼저 적어 둔 폴더에서 `rm -f ca.key db.key in.json`으로 남은 개인 키를 지운다.** 도중에 그만둘 때도 같다.

  이어서 콘솔에서 두 가지를 한다.

  - **DB가 인증서를 읽을 권한**: 정책에 아래 한 줄을 넣는다([OCI 문서](https://docs.oracle.com/en-us/iaas/mysql-database/doc/mandatory-policies-permissions.html)).

    ```text
    Allow any-user to read leaf-certificate-family in tenancy where all {request.principal.type = 'mysqldbsystem', request.resource.compartment.id = '<구획 OCID>'}
    ```

  - **DB의 인증서 바꾸기**: DB의 보안 인증서를 User defined로 바꾸고 방금 등록한 것을 고른다. [바꾸면 DB가 다시 시작된다](https://docs.oracle.com/en-us/iaas/mysql-database/doc/updating-security-certificate.html).

  **3. 웹 서버에서 확인하고 CA를 둔다.** `ca.pem`을 웹 서버로 옮기고, DB가 다시 Active가 된 뒤 그 폴더에서 한다. 비밀번호는 쓰지 않는다.

  ```bash
  H='<DB 상세 화면에 나온 접속 주소(호스트 이름)>'; F='<1번에서 적어 둔 지문>'
  same() { local g; g=$(openssl x509 -in ca.pem -noout -fingerprint -sha256) && [ "$(grep -c BEGIN ca.pem)" = 1 ] &&
    [ "${g#*=}" = "${F#*=}" ] || { echo "적어 둔 지문과 다름"; return 1; }; }
  tls() { local o; o=$(openssl s_client -starttls mysql -connect "$H:3306" -CAfile ca.pem -verify_hostname "$H" -verify_return_error </dev/null 2>/dev/null) &&
    grep -qxF "Verified peername: $H" <<< "$o" && grep -qF 'Verify return code: 0 (ok)' <<< "$o" || { echo "DB 인증서 확인 실패"; return 1; }; }
  same && tls && sudo install -D -b -o root -g root -m 0644 ca.pem /etc/cpc/mysql-ca.pem && echo "저장함"
  ```

  「저장함」이 나와야 한다. 지문이 다르거나 접속 확인이 실패하면 있던 CA 파일은 그대로 남는다.

  - **만료 전에 바꾼다.** 만료되면 웹이 DB에 접속하지 못해 로그인이 막힌다. 첫 인증서는 2028-01-02(일)까지다. DB와 웹이 다시 켜지는 동안은 로그인이 잠시 안 된다.
    1. 1번부터 새로 만들어 등록하되, DB의 인증서는 아직 바꾸지 않는다.
    2. 새 `ca.pem`을 웹 서버로 옮긴다. 3번 명령을 마지막 줄만 빼고 실행한 뒤, 아래로 새 CA를 이어 붙이고 웹을 다시 켠다. 이제 옛 인증서와 새 인증서가 모두 통과한다.

       ```bash
       same && sudo tee -a /etc/cpc/mysql-ca.pem < ca.pem > /dev/null && echo "이어 붙임"
       ```

    3. 「이어 붙임」이 나왔을 때만 DB의 인증서를 바꾸고 3번을 한다. 새 CA만 남는다. 웹을 한 번 더 다시 켠다.
  - **DB를 다시 만들었으면** 접속 주소를 먼저 본다. 같으면 등록해 둔 인증서를 새 DB에 넣고, 다르면 1번부터 한다.
  - **되돌리려면** DB의 보안 인증서를 Service defined로 바꾼다. 그 인증서로는 웹이 접속하지 못하므로, 그동안은 SQLite를 쓴다.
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
