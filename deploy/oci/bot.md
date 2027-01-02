# Discord 봇 서버 설치

⬜ 실제 OCI 서버에서는 아직 해 보지 않았다.

지금 봇이 하는 일은 시작할 때 봇 계정과 두 채널의 권한을 확인하고, 1분마다 웹 서버에 「살아 있음」을 보고하는 것이다. 알림은 보내지 않는다.

- 서버: Ubuntu, Python 3.12(`/usr/bin/python3.12`). 추가로 설치할 파이썬 패키지는 없다.
- 들어오는 포트는 SSH 말고 열지 않는다. 나가는 것은 Discord와 웹 서버(443)뿐이다.
- 「살아 있음」 보고에는 웹 서버의 `SERVER_GUARD_DB`(공용 DB, MySQL)가 필요하다. 웹 서버를 SQLite로 돌릴 때는 그 설정과 아래의 자격 해시를 넣지 않고,
  `bot.env`의 `CPC_BOT_API_TOKEN`과 `CPC_BOT_SERVICE_URL`을 **둘 다 비운다**. 봇은 계정과 채널 권한만 확인하고 켜져 있는다. 이때 1번은 건너뛰되 `bot.env` 파일은 만든다.

## 1. 접속 자격 만들기 (봇 서버에서)

```bash
sudo install -d -m 0755 /etc/cpc
sudo install -m 0600 -o root -g root bot.env.example /etc/cpc/bot.env
token=$(python3.12 -c 'import secrets; print(secrets.token_urlsafe(48))')
printf '%s' "$token" | sha256sum | cut -d' ' -f1      # 이 해시만 웹 서버에 옮긴다
sudo sed -i "s|^CPC_BOT_API_TOKEN=.*|CPC_BOT_API_TOKEN=$token|" /etc/cpc/bot.env
unset token
```

웹 서버의 `/etc/cpc/web.env`에 `SERVER_GUARD_BOT_TOKEN_SHA256=<해시>`를 넣고 `cpc-web`을 다시 켠다.

## 2. 코드 두기와 설정 채우기

```bash
sudo useradd --system --no-create-home --shell /usr/sbin/nologin cpc-bot
sudo install -d -m 0755 /opt/cpc-bot/releases/<커밋>
sudo tar -xzf cpc-<커밋>.tar.gz -C /opt/cpc-bot/releases/<커밋> ./code/server_guard/src   # 웹과 같은 묶음
sudo ln -sfn /opt/cpc-bot/releases/<커밋> /opt/cpc-bot/current
sudoedit /etc/cpc/bot.env          # Discord 토큰, 서비스 주소, 채널 ID 두 개
```

토큰과 자격은 명령줄·채팅·저장소에 적지 않는다.

## 3. 켜고 확인

```bash
sudo install -m 0644 cpc-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cpc-bot
journalctl -u cpc-bot -n 20 --no-pager
```

「봇 계정과 채널 권한을 확인했습니다」와 「웹 서버에 살아 있음을 보고합니다」가 보이면 된다.

## 자격을 바꾸거나 막을 때

- 바꾸기: 웹 서버의 해시 설정에 새 해시를 쉼표로 더해 다시 켠다 → 봇의 값을 바꿔 다시 켠다 → 옛 해시를 지운다.
- 막기: 웹 서버에서 해시를 지우고 다시 켠다.
