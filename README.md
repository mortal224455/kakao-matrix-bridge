# kakao-matrix-bridge

Gotify / Telegram / 웹훅 알림을 **카카오톡 특정 채팅방**으로 보내기 위한 Docker Compose 묶음입니다.
Synology DSM 7.4 (Container Manager) 기준으로 작성했습니다.

```

Gotify├─▶ relay ─▶ Matrix 방(카톡 포털) ─▶ kakaobridge ─▶ 카카오톡 방
              (Synapse + Postgres)
```

Gotify 단일 전송으로 변경 1219


포함된 것: Synapse, PostgreSQL, [libhwang50/kakaobridge](https://github.com/libhwang50/kakaobridge)(소스 빌드), 알림 중계기(`relay/`).

## ⚠️ 먼저 읽으세요

- kakaobridge는 카카오의 **비공식 프로토콜(LOCO)** 을 사용합니다. 카카오 약관상 **계정 제재 위험**이 있으니 **부계정으로 먼저 테스트**하세요.
- 카카오는 계정당 **모바일 서브 디바이스를 1개**만 허용합니다. 브릿지가 그 자리를 차지하므로 기존 태블릿 등의 로그인이 풀릴 수 있습니다.
- 카카오 비밀번호가 브릿지 DB에 저장됩니다(세션 갱신용).
- 업스트림은 신생 프로젝트이고 카카오가 프로토콜을 바꾸면 깨질 수 있습니다. 이 레포는 **실제 실행 검증 전** 상태이므로 첫 설치 때 로그를 보며 다듬어야 할 수 있습니다.

## 설치 (DSM 7.4)

1. SSH를 켜고 NAS에 레포를 받습니다.
   ```bash
   cd /volume1/docker
   git clone https://github.com/mortal224455/kakao-matrix-bridge && cd kakao-matrix-bridge
   cp .env.example .env && nano .env   # MATRIX_SERVER_NAME, MATRIX_ADMIN_USER, POSTGRES_PASSWORD, RELAY_ADMIN_PASSWORD
   cp relay.env.example relay.env      # (선택) 알림 중계기 전용 값. 비워둬도 되고 나중에 웹 화면에서 입력 가능
   ```
   `MATRIX_SERVER_NAME`은 **나중에 바꿀 수 없습니다.**
2. 설정 생성 (이미지 빌드 포함, 수 분 소요):
   ```bash
   sudo bash scripts/setup.sh
   ```
3. 실행 및 관리자 계정 생성:
   ```bash
   sudo docker compose up -d
   sudo bash scripts/create-user.sh      # .env 의 MATRIX_ADMIN_USER 와 같은 이름으로, 관리자 yes
   ```
4. 외부 접속: DSM 제어판 → 로그인 포털 → 고급 → 역방향 프록시에서
   `https://MATRIX_SERVER_NAME:443` → `http://localhost:8008` 규칙 추가, 인증서 지정, 공유기 443 포트포워딩.
5. Element로 로그인합니다(홈서버 주소 = `https://MATRIX_SERVER_NAME`).

## 카카오톡 연결

1. Element에서 브릿지 봇(이름은 `data/kakaobridge/config.yaml`의 `appservice.bot.username` 참고)에게 DM을 보내 `login` 입력.
2. 카카오 계정 ID/비밀번호를 입력하면 4자리 코드가 나옵니다. 이미 로그인된 카톡 기기에서 코드를 승인합니다.
3. 채팅 목록이 Matrix 방으로 초대됩니다. 알림을 받을 카톡방에 해당하는 **포털 방**을 확인하고, 방 설정 → 고급에서 **방 ID**를 복사합니다.
4. 포털 방은 **암호화(E2EE)를 켜지 마세요.** 중계기가 평문 API로 전송합니다.

## 알림 중계기 (웹 관리 화면)

`docker compose up -d` 로 중계기도 함께 실행됩니다. 브라우저에서 `http://NAS주소:8090` 에 접속하세요
(사용자 `admin`, 비밀번호는 `.env` 의 `RELAY_ADMIN_PASSWORD`).

1. **Matrix 연결**: 홈서버 주소 확인 → 사용자 이름/비밀번호로 로그인 → "방 목록 불러오기"에서 카톡 포털 방 선택
2. **입력원 켜기**: Gotify(서버 주소 + 클라이언트 토큰), Telegram(봇 토큰, 허용할 채팅은 화면에서 클릭으로 추가), 웹훅(토큰 확인)
3. **설정 저장** → "테스트 메시지 보내기"로 카톡 방에 도착하는지 확인

`relay.env` 에 Gotify/Telegram/Matrix 값을 미리 적어두면 **최초 실행 때만** 기본값으로 쓰입니다. `settings.json` 이 생긴 뒤에는 웹 화면에서 수정하세요(`relay.env` 를 고쳐도 반영되지 않습니다).

설정은 `data/relay/settings.json` 에 저장됩니다(토큰 포함, 파일 권한 600). 비밀번호는 저장하지 않습니다.
관리 화면은 HTTP Basic 인증만 쓰므로 **집 내부망에서만 쓰거나, 외부 노출 시 역방향 프록시로 HTTPS를 씌우세요.**
웹훅 주소 `/notify` 는 관리 화면 인증과 별개로 웹훅 토큰으로만 보호됩니다.

보안을 더 챙기려면 알림 전용 Matrix 계정(예: `@alert`)을 만들어 포털 방에 초대하고 브릿지 relay 모드(`set-relay`)를 설정한 뒤, 그 계정으로 로그인하세요.

## 업데이트 / 문제 해결

- kakaobridge 업데이트: `.env`의 `KAKAOBRIDGE_REF`를 새 커밋으로 바꾸고 `docker compose build --no-cache kakaobridge && docker compose up -d`
- 로그: `docker compose logs -f kakaobridge`
- `status 12` 비밀번호 오류 / `-100` 기기 해제됨(`login` 재실행) / `KICKOUT` 같은 토큰으로 다른 세션이 접속 중.
- 브릿지가 Synapse에 연결 못 함: `data/kakaobridge/registration.yaml`의 `url`이 `http://kakaobridge:29319`인지 확인.
- 빌드 실패: `GO_VERSION`을 올리거나 업스트림 README의 요구 버전을 확인하세요.
- Synology에서 `PermissionError: ... '/data/homeserver.yaml'`: 공유폴더 ACL 상속 때문입니다. `setup.sh` 가 `data/` 의 ACL 을 제거하도록 되어 있지만, 이미 만들어진 `data/` 가 있으면 첫 설치 단계에서는 `sudo rm -rf data` 후 `setup.sh` 를 다시 실행하세요.
- 빌드 중 `no space left on device`: 업스트림 Makefile 이 Go 임시 폴더를 `/dev/shm`(64MB)에 두는 탓입니다. `kakaobridge/Dockerfile` 이 `GOTMPDIR=/gotmp` 로 우회합니다.
- Dockhand 등 웹 UI의 "스택 만들기"로 이 compose 를 올리면 `./relay.env`, `./kakaobridge`, `./data` 같은 상대경로를 UI 의 자체 폴더 기준으로 찾아 실패합니다. 레포 폴더에서 `sudo docker compose up -d` 로 올리고, UI 는 상태/로그 확인용으로 쓰세요.

## 데이터 / 백업

`data/` 아래(postgres, synapse, kakaobridge)가 전부입니다. 이 폴더와 `.env`는 **커밋하지 마세요**(`.gitignore` 처리됨). kakaobridge는 DB를 지우면 카카오 기기 재등록이 필요합니다.

## 라이선스

이 레포의 설정 파일/스크립트는 원하는 라이선스를 붙이세요. kakaobridge는 AGPL-3.0, 이 레포는 소스를 포함하지 않고 빌드 시 받아옵니다.
