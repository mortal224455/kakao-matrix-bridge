# 설치 후기 / 문제 해결 (Synology DSM 7.4)

실제로 NAS에 설치하면서 겪은 문제와 해결 방법을 모았습니다.
비밀번호, 토큰, 전화번호 같은 값은 모두 자리표시자(`<...>`)로 적었습니다.

## 설치 진행 순서 요약

1. 레포를 받고 `.env`를 만든다.
2. `sudo bash scripts/setup.sh` → `sudo docker compose up -d`
3. `sudo bash scripts/create-user.sh`로 관리자 계정 생성
4. Element에서 로그인 → 새 방(암호화 끔) 생성 → 브릿지 봇 초대 → `login qr` (또는 `login passcode`)
5. 알림 중계기 설정 화면(`http://NAS주소:<RELAY_PORT>`, 기본 8090)에서 Matrix 로그인 → 포털 방 선택 → 테스트 메시지 → 설정 저장

## 서비스 이름

compose 서비스 이름은 `postgres`가 아니라 **`db`** 입니다.

```
sudo docker compose exec -T db psql -U synapse -d synapse
```

명령은 반드시 프로젝트 폴더(`docker-compose.yml`이 있는 곳)에서 실행하세요.
다른 폴더에서는 `no configuration file provided: not found`가 나옵니다.

## `.env`의 `POSTGRES_PASSWORD`가 비어 있을 때

증상:

```
required variable POSTGRES_PASSWORD is missing a value
```

`setup.sh`가 만든 Synapse 설정(`data/synapse/homeserver.yaml`)의 DB 비밀번호와
`.env`의 `POSTGRES_PASSWORD`는 같아야 합니다. 값이 비었다면 설정 파일에서 다시 채웁니다.

```
PW=$(sudo awk '/^database/{f=1} f&&/password:/{print $2; exit}' data/synapse/homeserver.yaml)
sudo sed -i "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$PW/" .env
sudo docker compose ps
```

주의: 이 값은 **DB 접속 비밀번호**입니다. Matrix 계정의 `password_hash`와 다른 값이므로
혼동하지 마세요. `.env`는 절대 커밋하지 않습니다.

## `create-user.sh`에서 `User ID already taken`

계정이 이미 있다는 뜻입니다. 새 이름으로 만들거나, 비밀번호를 재설정하세요.

### 비밀번호 재설정 (Synapse DB 직접 수정)

해시를 복사해 붙여넣으면 `$`가 깨지기 쉬우므로, 변수로 한 번에 처리합니다.

```
H=$(sudo docker compose exec -T synapse hash_password -c /data/homeserver.yaml -p '<새비밀번호>')
echo "$H" | cut -c1-7          # $2b$12$ 가 나와야 정상

sudo docker compose exec -T db psql -U synapse -d synapse -v h="$H" <<'EOF'
UPDATE users SET password_hash=:'h' WHERE name='@<사용자>:<MATRIX_SERVER_NAME>';
EOF
```

`UPDATE 1`이 나오면 성공입니다. `-p`로 넘긴 비밀번호는 셸 기록에 남으니 나중에 바꾸세요.

참고: 대화형 `hash_password`는 숨김 입력이 터미널에 따라 꼬여
`Passwords do not match`가 반복될 수 있습니다. 이때 `-p` 옵션을 쓰세요.

계정이 정상인지 중계기 화면과 별개로 확인하려면:

```
curl -s -X POST http://localhost:8008/_matrix/client/v3/login \
  -H 'Content-Type: application/json' \
  -d '{"type":"m.login.password","identifier":{"type":"m.id.user","user":"<사용자>"},"password":"<비밀번호>"}'
```

응답에 `access_token`이 들어 있으니 값이 노출되었다면 로그아웃으로 폐기하세요.

```
curl -s -X POST http://localhost:8008/_matrix/client/v3/logout -H 'Authorization: Bearer <토큰>'
```

## `429 Too Many Requests (rc_login.address)`

중계기 화면에서 로그인할 때 `Too Many Requests`가 나오면 Synapse의 로그인 속도 제한에
걸린 것입니다. 계정이나 주소 문제가 아닙니다. 몇 분 기다리거나, 설치 중에만 제한을 완화하세요.

`data/synapse/homeserver.yaml`에 추가 (이미 `rc_login:`이 있는지 `grep -n rc_login`으로 먼저 확인):

```
rc_login:
  address:
    per_second: 1
    burst_count: 20
  account:
    per_second: 1
    burst_count: 20
  failed_attempts:
    per_second: 1
    burst_count: 20
```

```
sudo docker compose restart synapse
```

**설치가 끝나면 이 블록은 지우세요.**

## 중계기 화면의 홈서버 주소

중계기 컨테이너가 Synapse에 접속하는 주소이므로 `http://synapse:8008`(도커 내부 주소)이 맞습니다.
`localhost`로 바꾸면 중계기 자신을 가리켜서 실패합니다. 확인 방법:

```
sudo docker compose exec relay python -c "import urllib.request;print(urllib.request.urlopen('http://synapse:8008/_matrix/client/versions').read()[:80])"
```

## 외부 접속 (역방향 프록시)

외부 주소로 `It works! Synapse is running` 화면이 보이면 프록시와 인증서는 정상입니다.
Element에서 홈서버로 인식되지 않으면 아래를 확인하세요.

- 브라우저에서 `https://<외부주소>/_matrix/client/versions`가 JSON으로 열리는지
- `curl -si -H "Origin: https://app.element.io" https://<외부주소>/_matrix/client/versions` 응답에
  `access-control-allow-origin` 헤더가 있는지

LAN에서는 Element Desktop으로 `http://<NAS주소>:8008`에 직접 접속하면 가장 빠릅니다.

## 카카오톡 연결 (Element에서)

1. 새 방을 만든다. **암호화(E2EE)를 끈다.** 방을 만든 뒤에는 암호화를 끌 수 없습니다.
2. 브릿지 봇(`@kakaotalkbot:<MATRIX_SERVER_NAME>`)을 초대하면 이 방이 관리 방이 된다.
3. 로그인 방식을 골라 입력한다. `login`만 입력하면 안 된다.
   - `login qr` (권장): 아이디/비밀번호를 입력하지 않는다. 방에 나온 QR을 이미 로그인된 카톡 기기의
     QR 스캐너로 스캔하고, 폰이 코드를 물으면 관리 방에 표시된 4자리 코드를 입력한다.
     QR이 만료되면 `login qr`을 다시 입력한다.
   - `login passcode`: 카카오 로그인 ID 입력 → 비밀번호 입력 → 4자리 코드가 나오면
     이미 로그인된 카톡 기기에서 승인한다.
   - 명령이 인식되지 않으면 앞에 `!kakaotalk `을 붙인다.
4. (passcode 방식) 로그인 ID는 이메일이 아니라 **카카오톡에 가입할 때 쓴 전화번호**이며,
   봇이 보여주는 형식(`+82 10-xxxx-xxxx`, 앞의 0 제외)으로 입력한다.
5. (passcode 방식) 로그인이 끝나면 관리 방에 남은 전화번호/비밀번호 메시지를 **삭제**한다. QR 방식은 해당 없음.

### 알아둘 점

- 관리 방에서 `login qr`, `login passcode`, `help` 같은 명령이 아닌 내용을 보내면
  `Unknown command, use the help command for help.`가 나옵니다. 정상입니다.
- 포털 방(카톡 채팅방)은 해당 채팅방에 **메시지가 오가거나 동기화될 때** 만들어지고 초대가 옵니다.
  알림 받을 방에서 메시지를 하나 보내면 초대가 옵니다.
- 부계정으로 먼저 테스트하세요. 서브 디바이스 슬롯을 하나 차지합니다.

## 중계기가 `port is already allocated` 로 시작하지 않을 때

증상: `docker compose up -d` 에서 `Bind for 0.0.0.0:8090 failed: port is already allocated`.
NAS 의 다른 컨테이너가 같은 포트를 쓰는 것입니다. 누가 쓰는지 확인하고 `.env` 의 `RELAY_PORT` 를 바꾸세요.

```
sudo docker ps --format '{{.Names}}  {{.Ports}}' | grep 8090
sudo sed -i 's/^RELAY_PORT=.*/RELAY_PORT=8091/' .env
sudo docker compose up -d relay
```

## 로그 확인

```
cd <프로젝트 폴더>
sudo docker compose logs --tail=50 kakaobridge
sudo docker compose logs --tail=30 synapse
sudo docker compose logs --tail=30 relay
```

로그를 공유할 때는 비밀번호, 토큰, 전화번호가 들어 있지 않은지 먼저 확인하세요.

## 설치 완료 후 정리

- [ ] `homeserver.yaml`에 임시로 넣은 `rc_login` 완화 블록 제거 후 `docker compose restart synapse`
- [ ] 테스트용으로 쓴 Matrix 비밀번호 변경
- [ ] 관리 방에 남은 카카오 계정 정보 메시지 삭제
- [ ] 노출된 적 있는 토큰/비밀번호 폐기 또는 변경
- [ ] `.env`, `data/`가 커밋되지 않았는지 확인 (`git status`)
