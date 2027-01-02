# Discord 봇 서버 설치

⬜ 실제 OCI 서버에서는 아직 해 보지 않았다.

지금 봇이 하는 일은 시작할 때 봇 계정과 두 채널의 권한을 확인하고, 1분마다 웹 서버에 「살아 있음」을 보고하는 것이다. 알림은 보내지 않는다.

- 서버: Ubuntu, Python 3.12(`/usr/bin/python3.12`). 추가로 설치할 파이썬 패키지는 없다.
- 들어오는 포트는 SSH 말고 열지 않는다. 나가는 것은 Discord와 웹 서버(443)뿐이다.
- 「살아 있음」 보고에는 웹 서버의 `SERVER_GUARD_DB`(공용 DB, MySQL)가 필요하다. MySQL 접속 패키지(`PyMySQL`)가 `requirements-web.txt`에 든 판(#656 병합 뒤)을
  웹 서버에 설치한 다음에 켠다. 그전 판에 MySQL 주소를 넣으면 웹 서버가 켜지지 않는다.
- 웹 서버를 SQLite로 돌릴 때는 그 설정과 아래의 자격 해시를 넣지 않고, `bot.env`의 `CPC_BOT_API_TOKEN`과 `CPC_BOT_SERVICE_URL`을 **둘 다 비운다**.
  봇은 계정과 채널 권한만 확인하고 켜져 있는다. 이때는 2번을 건너뛴다.
- 웹 서버를 MySQL에서 SQLite로 되돌리면 자격 해시가 남아 있어도 웹은 켜지고 봇 창구만 꺼진다. 봇에는 「살아 있음 보고가 거절됐습니다」가 1분마다 남으므로
  `bot.env`의 위 두 값을 비우고 `sudo systemctl restart cpc-bot`을 한다. 다시 MySQL로 켤 때는 두 값을 되돌린다.
- 새 판을 설치할 때 `install.sh`에 「SERVER_GUARD_DB가 없어 봇 창구를 붙이지 않습니다」가 한 번 보이는 것은 정상이다(DB 주소를 빼고 미리 불러와 보는 단계다).

## 1. 코드와 설정 파일 두기 (두 구성 공통)

웹 서버에 올리는 것과 같은 묶음을 봇 서버에 옮긴 뒤 그 폴더에서 한다.

```bash
sudo useradd --system --no-create-home --shell /usr/sbin/nologin cpc-bot
sudo install -d -m 0755 /opt/cpc-bot/releases/<커밋> /etc/cpc
sudo tar -xzf cpc-<커밋>.tar.gz -C /opt/cpc-bot/releases/<커밋> ./code/server_guard/src ./deploy/bot.env.example ./deploy/cpc-bot.service
sudo ln -sfn /opt/cpc-bot/releases/<커밋> /opt/cpc-bot/current
sudo install -m 0600 -o root -g root /opt/cpc-bot/current/deploy/bot.env.example /etc/cpc/bot.env
```

## 2. 접속 자격 만들기 (MySQL 구성만, 봇 서버에서)

자격은 파일에 바로 쓰고 명령의 인수로 넘기지 않는다. 출력되는 것은 해시뿐이다.

```bash
sudo python3.12 - <<'PY'
import hashlib, pathlib, re, secrets
path = pathlib.Path("/etc/cpc/bot.env")
token = secrets.token_urlsafe(48)
text, found = re.subn(r"(?m)^CPC_BOT_API_TOKEN=.*$", "CPC_BOT_API_TOKEN=" + token, path.read_text(encoding="utf-8"))
if found != 1:
    raise SystemExit("bot.env에 CPC_BOT_API_TOKEN 줄이 하나 있어야 합니다")
path.write_text(text, encoding="utf-8")
print(hashlib.sha256(token.encode()).hexdigest())   # 이 해시만 웹 서버에 옮긴다
PY
```

웹 서버의 `/etc/cpc/web.env`에 `SERVER_GUARD_BOT_TOKEN_SHA256=<해시>`를 넣고 `cpc-web`을 다시 켠다.

## 3. 설정 채우고 켜기

```bash
sudoedit /etc/cpc/bot.env          # Discord 토큰, 채널 ID 두 개, (MySQL 구성) 서비스 주소
sudo install -m 0644 /opt/cpc-bot/current/deploy/cpc-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cpc-bot
journalctl -u cpc-bot -n 20 --no-pager
```

토큰과 자격은 명령줄·채팅·저장소에 적지 않는다.

구성에 따라 보여야 하는 줄이 다르다.

| 구성 | 보여야 하는 줄 |
|---|---|
| SQLite | 「봇 계정과 채널 권한을 확인했습니다」, 「웹 서버 설정이 없어 「살아 있음」을 보고하지 않습니다」 |
| MySQL | 「봇 계정과 채널 권한을 확인했습니다」, 「웹 서버에 살아 있음을 보고합니다」 |

## 자격을 바꾸거나 막을 때

### 바꾸기

1. 봇 서버에서 옛 설정을 root만 읽는 사본으로 둔다: `sudo cp -p /etc/cpc/bot.env /root/bot.env.old`
2. 2번의 명령을 다시 실행해 새 자격을 만든다. 출력된 해시를 웹 서버의 해시 설정에 쉼표로 더하고 `cpc-web`을 다시 켠다.
3. 봇 서버에서 `sudo systemctl restart cpc-bot`
4. 웹 서버에서 옛 해시를 지우고 **`cpc-web`을 한 번 더 다시 켠다**(다시 켜기 전에는 옛 자격이 통한다).
5. 새 자격이 접수되는지: `sudo systemctl restart cpc-bot`을 하고, **이번에 켠 봇의 로그만** 본다.
   `journalctl _SYSTEMD_INVOCATION_ID="$(systemctl show cpc-bot -p InvocationID --value)"`
   「웹 서버에 살아 있음을 보고합니다」가 **보여야** 한다(몇 초 걸린다). 이 줄은 보고가 HTTP 200을 받았을 때만 남는다.
   `--since`처럼 시간으로 고르면 4번 전에 켠 봇의 줄이 함께 보일 수 있다. 거절 메시지가 없다는 것만으로도 확인이 아니다.
6. 옛 자격이 거절되는지: 아래가 `401`을 출력해야 한다. `403`은 자격을 보기 전에 막힌 것이라 확인이 아니다. 같은 명령을 4번 앞에서 실행하면 `200`이 나온다.
   자격은 파일에서 읽고 명령의 인수로 넘기지 않는다.

```bash
sudo python3.12 - <<'PY'
import http.client, pathlib, urllib.parse
lines = pathlib.Path("/root/bot.env.old").read_text(encoding="utf-8").splitlines()
env = dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
url = urllib.parse.urlsplit(env["CPC_BOT_SERVICE_URL"])
if url.scheme != "https":
    raise SystemExit("서비스 주소는 https여야 합니다")
connection = http.client.HTTPSConnection(url.netloc, timeout=10)          # 다른 주소로 가라는 응답은 따라가지 않는다
connection.request("POST", url.path.rstrip("/") + "/bot/heartbeat", body=b"{}", headers={
    "Authorization": "Bearer " + env["CPC_BOT_API_TOKEN"], "Origin": f"{url.scheme}://{url.netloc}",    # 봇이 보내는 것과 같다
    "Content-Type": "application/json", "User-Agent": "cpc-discord-bot"})
print(connection.getresponse().status)
PY
```

7. 5번과 6번이 모두 맞으면 교체가 끝난 것이다. 사본을 지운다: `sudo rm /root/bot.env.old`

### 막기

웹 서버에서 해시를 지우고 `cpc-web`을 다시 켠다.
