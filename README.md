# kakao-matrix-bridge

Gotify 알림을 **카카오톡 특정 채팅방**으로 보내기 위한 Docker Compose 묶음입니다.
Synology DSM 7.4 (Container Manager) 기준으로 작성했습니다.

```
Gotify ─▶ relay ─▶ Matrix 방(카톡 포털) ─▶ kakaobridge ─▶ 카카오톡 방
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

1. Element에서 브릿지 봇(이름은 `data/kakaobridge/config.yaml`의 `appservice.bot.username` 참고)에게 DM을 보내 로그인 방식을 골라 입력합니다. `login`만 입력하면 안 되고 방식을 붙여야 합니다.
   - **`login qr` (권장)**: 카카오 ID/비밀번호를 묻지 않습니다. 방에 나온 QR을 이미 로그인된 카톡 기기의 QR 스캐너로 스캔하고, 폰이 코드를 물으면 방에 표시된 4자리 코드를 입력합니다. 나중에 토큰 갱신이 필요해지면 `login qr`을 다시 해야 합니다.
   - **`login passcode`**: 카카오 ID/비밀번호를 입력하면 4자리 코드가 나옵니다. 이미 로그인된 카톡 기기에서 코드를 승인합니다. 비밀번호가 브릿지 DB에 저장되어 자동 갱신됩니다.
   - 명령이 인식되지 않으면 앞에 `!kakaotalk `을 붙여 보세요 (`!kakaotalk login qr`).
2. 로그인이 승인되면 브릿지가 세션을 시작합니다. 로그인 후 브릿지가 카카오톡 계정의 Info Talk(PC·보조 기기) 승인을 필요할 때 자동으로 켭니다(업스트림 동작).
3. 채팅 목록이 Matrix 방으로 초대됩니다. 알림을 받을 카톡방에 해당하는 **포털 방**을 확인하고, 방 설정 → 고급에서 **방 ID**를 복사합니다.
4. 포털 방은 **암호화(E2EE)를 켜지 마세요.** 중계기가 평문 API로 전송합니다.

## 알림 중계기 (웹 관리 화면)

`docker compose up -d` 로 중계기도 함께 실행됩니다. 브라우저에서 `http://NAS주소:8090` 에 접속하세요
(사용자 `admin`, 비밀번호는 `.env` 의 `RELAY_ADMIN_PASSWORD`).

1. **Matrix 연결**: 홈서버 주소 확인 → 사용자 이름/비밀번호로 로그인 → "방 목록 불러오기"에서 카톡 포털 방 선택
2. **Gotify 켜기**: 서버 주소 + 클라이언트 토큰(Gotify 의 Clients 메뉴에서 만든 토큰이며 앱 토큰이 아닙니다)
3. **설정 저장** → "테스트 메시지 보내기"로 카톡 방에 도착하는지 확인

`relay.env` 에 Gotify/Matrix 값을 미리 적어두면 **최초 실행 때만** 기본값으로 쓰입니다. `settings.json` 이 생긴 뒤에는 웹 화면에서 수정하세요(`relay.env` 를 고쳐도 반영되지 않습니다).

설정은 `data/relay/settings.json` 에 저장됩니다(토큰 포함, 파일 권한 600). 비밀번호는 저장하지 않습니다.
관리 화면은 HTTP Basic 인증만 쓰므로 **집 내부망에서만 쓰거나, 외부 노출 시 역방향 프록시로 HTTPS를 씌우세요.**

### 앱별 카톡방과 전송 규칙

- **앱별 방 지정**: Gotify 앱 이름(또는 앱 ID)별로 알림을 보낼 포털 방을 정합니다. 목록에 없는 앱은 기본 방으로 가고, 앱마다 최소 우선순위를 따로 줄 수 있습니다. (`/routing` 화면에서도 같은 설정을 할 수 있습니다.)
- **전송 규칙**(기본값은 모두 꺼짐 = 알림이 오는 대로 전부 전송): 중복 제거(같은 내용이 N초 안에 다시 오면 생략), 방별 분당 최대 전송 수(초과분은 생략하고 1분 뒤 요약 1건), 중요 알림(우선순위 기준 이상)의 반복 전송(최대 5회, 간격 최소 60초).
- **우선순위 이모티콘**(기본값은 꺼짐): 우선순위 범위(0~10)마다 알림 앞에 붙일 이모티콘을 직접 정합니다. 예) 0~3 ℹ️, 4~7 🔔, 8~9 ⚠️, 10 🚨. 범위가 겹치면 위의 규칙이 먼저 적용되고, 어느 범위에도 없으면 붙이지 않습니다. 설정 화면의 "예시로 채우기"로 시작할 수 있습니다.
- 반복 전송은 카카오 비공식 연결의 계정 제재 위험을 키울 수 있으니 횟수는 적게, 간격은 길게 두세요.
- 입력원은 Gotify 만 지원합니다.

보안을 더 챙기려면 알림 전용 Matrix 계정(예: `@alert`)을 만들어 포털 방에 초대하고 브릿지 relay 모드(`set-relay`)를 설정한 뒤, 그 계정으로 로그인하세요.

## 업데이트 / 문제 해결

- kakaobridge 업데이트: `.env`의 `KAKAOBRIDGE_REF`를 새 커밋으로 바꾸고 `docker compose build --no-cache kakaobridge && docker compose up -d`. 기본값은 확인된 커밋(`6cc4fce`, 2026-12-24)으로 고정되어 있어 업스트림이 바뀌어도 빌드 결과가 달라지지 않습니다. 최신 개발 버전을 쓰려면 `main`으로 바꾸세요. 커밋 번호는 <https://github.com/libhwang50/kakaobridge/commits/main> 에서 확인합니다.
- 로그: `docker compose logs -f kakaobridge`
- `status 12` 비밀번호 오류 / `-100` 기기 해제됨(`login qr` 또는 `login passcode` 재실행. QR 로그인 중에 나오는 `-100`은 코드 입력 단계라 정상) / `KICKOUT` 같은 토큰으로 다른 세션이 접속 중.
- 브릿지가 Synapse에 연결 못 함: `data/kakaobridge/registration.yaml`의 `url`이 `http://kakaobridge:29319`인지 확인.
- 빌드 실패: `GO_VERSION`을 올리거나 업스트림 README의 요구 버전을 확인하세요.
- Synology에서 `PermissionError: ... '/data/homeserver.yaml'`: 공유폴더 ACL 상속 때문입니다. `setup.sh` 가 `data/` 의 ACL 을 제거하도록 되어 있지만, 이미 만들어진 `data/` 가 있으면 첫 설치 단계에서는 `sudo rm -rf data` 후 `setup.sh` 를 다시 실행하세요.
- 빌드 중 `no space left on device`: 업스트림 Makefile 이 Go 임시 폴더를 `/dev/shm`(64MB)에 두는 탓입니다. `kakaobridge/Dockerfile` 이 `GOTMPDIR=/gotmp` 로 우회합니다.
- Dockhand 등 웹 UI의 "스택 만들기"로 이 compose 를 올리면 `./relay.env`, `./kakaobridge`, `./data` 같은 상대경로를 UI 의 자체 폴더 기준으로 찾아 실패합니다. 레포 폴더에서 `sudo docker compose up -d` 로 올리고, UI 는 상태/로그 확인용으로 쓰세요.
- 중계기가 `Bind for 0.0.0.0:8090 failed: port is already allocated` 로 시작하지 않음: NAS 의 다른 컨테이너가 8090 을 쓰고 있는 것입니다. `.env` 의 `RELAY_PORT` 를 다른 번호(예: `8091`)로 바꾸고 `docker compose up -d relay` 하세요.
- 그 밖에 설치 중 겪은 문제와 해결은 [TROUBLESHOOTING.md](TROUBLESHOOTING.md) 에 정리해 두었습니다.

## 데이터 / 백업

`data/` 아래(postgres, synapse, kakaobridge)가 전부입니다. 이 폴더와 `.env`는 **커밋하지 마세요**(`.gitignore` 처리됨). kakaobridge는 DB를 지우면 카카오 기기 재등록이 필요합니다.

## 라이선스

이 레포의 설정 파일/스크립트는 원하는 라이선스를 붙이세요. kakaobridge는 AGPL-3.0, 이 레포는 소스를 포함하지 않고 빌드 시 받아옵니다.

## 상표

KakaoTalk(카카오톡)은 Kakao Corp. 의 상표이며, 이 프로젝트는 카카오와 무관한 비공식 프로젝트입니다. 관리 화면의 아이콘은 이 레포에서 직접 만든 것이며 카카오톡 로고가 아닙니다.
