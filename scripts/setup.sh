#!/usr/bin/env bash
# 최초 1회: Synapse / kakaobridge 설정 파일을 생성하고 필요한 값을 채워 넣습니다.
# DSM 에서는 root 권한이 필요합니다:  sudo bash scripts/setup.sh
set -euo pipefail
cd "$(dirname "$0")/.."

[ -f .env ] || { echo ".env 가 없습니다. cp .env.example .env 후 값을 채우세요."; exit 1; }
set -a; . ./.env; set +a
: "${MATRIX_SERVER_NAME:?}" "${MATRIX_ADMIN_USER:?}" "${POSTGRES_PASSWORD:?}"

# relay 전용 환경파일 (compose 의 env_file 이 존재를 요구하므로 없으면 예제로 생성)
[ -f relay.env ] || { cp relay.env.example relay.env; chmod 600 relay.env; }

DC="docker compose"
YQ="docker run --rm -u 0 -e MX_DOMAIN -e MX_ADMIN -e PGPASS -e DB_URI"
export MX_DOMAIN="$MATRIX_SERVER_NAME" MX_ADMIN="$MATRIX_ADMIN_USER" PGPASS="$POSTGRES_PASSWORD"
export DB_URI="postgres://synapse:${POSTGRES_PASSWORD}@db/kakaobridge?sslmode=disable"

mkdir -p data
# Synology DSM: 공유폴더 ACL 이 상속되면 컨테이너 사용자(synapse 991 등)가 data/ 아래에 쓰지 못한다
# (Permission denied: '/data/homeserver.yaml'). data 의 ACL 을 제거한 뒤 하위 폴더를 만든다.
if command -v synoacltool >/dev/null 2>&1; then
  synoacltool -del data >/dev/null 2>&1 || true
  chmod 755 data
fi
mkdir -p data/postgres data/synapse data/kakaobridge data/relay

echo "==> 1/5 Synapse 기본 설정 생성"
if [ ! -f data/synapse/homeserver.yaml ]; then
  docker run --rm -v "$PWD/data/synapse:/data" \
    -e SYNAPSE_SERVER_NAME="$MATRIX_SERVER_NAME" -e SYNAPSE_REPORT_STATS=no \
    matrixdotorg/synapse:latest generate
fi

echo "==> 2/5 homeserver.yaml 패치 (Postgres, 연합 끄기, 브릿지 registration 등록)"
$YQ -v "$PWD/data/synapse:/workdir" mikefarah/yq -i '
  .database = {"name":"psycopg2","args":{"user":"synapse","password":strenv(PGPASS),"database":"synapse","host":"db","cp_min":5,"cp_max":10}} |
  .app_service_config_files = ["/data/kakaobridge-registration.yaml"] |
  .federation_domain_whitelist = [] |
  .listeners[0].bind_addresses = ["0.0.0.0"]
' homeserver.yaml

echo "==> 3/5 kakaobridge 이미지 빌드 (수 분 소요)"
$DC build kakaobridge

echo "==> 4/5 kakaobridge 예제 설정 생성 및 패치"
if [ ! -f data/kakaobridge/config.yaml ]; then
  $DC run --rm --no-deps kakaobridge --config /data/config.yaml --generate-example-config
fi
printf 'bridge:\n  permissions:\n    "*": relay\n    "%s": user\n    "%s": admin\n' \
  "$MATRIX_SERVER_NAME" "$MATRIX_ADMIN_USER" > data/kakaobridge/.perm.yaml
$YQ -v "$PWD/data/kakaobridge:/workdir" mikefarah/yq -i '
  .homeserver.address = "http://synapse:8008" |
  .homeserver.domain = strenv(MX_DOMAIN) |
  .appservice.address = "http://kakaobridge:29319" |
  .appservice.hostname = "0.0.0.0" |
  .appservice.port = 29319 |
  .database.type = "postgres" |
  .database.uri = strenv(DB_URI) |
  .bridge.permissions = load(".perm.yaml").bridge.permissions |
  .network.ask_for_credentials = true
' config.yaml
rm -f data/kakaobridge/.perm.yaml

echo "==> 5/5 registration.yaml 생성"
$DC run --rm --no-deps kakaobridge --config /data/config.yaml --generate-registration

chmod 640 data/synapse/homeserver.yaml data/kakaobridge/config.yaml data/kakaobridge/registration.yaml
chmod 750 data/synapse data/kakaobridge
chown -R 991:991 data/synapse
chown -R 65532:65532 data/kakaobridge
# registration.yaml 은 synapse(991)도 읽어야 한다(Permission denied: /data/kakaobridge-registration.yaml). 그룹만 991 로 바꿔 640 을 유지한다.
chgrp 991 data/kakaobridge/registration.yaml

cat <<MSG

완료. 다음 단계:
  1) docker compose up -d
  2) bash scripts/create-user.sh     # 관리자 Matrix 계정 생성 (${MATRIX_ADMIN_USER})
  3) Element 로 로그인 → 브릿지 봇과 DM → 'login qr' (또는 'login passcode') 입력
자세한 내용은 README.md 를 보세요.
MSG
