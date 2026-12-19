#!/usr/bin/env bash
# 알림 중계기용 access token 발급.  사용: bash scripts/get-token.sh 사용자명
# (사용자명은 @ 와 :도메인 없이, 예: me)
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
USER_LOCAL="${1:?사용법: get-token.sh <사용자명>}"
read -r -s -p "비밀번호: " PW; echo
RESP="$(curl -sS -X POST "http://localhost:${SYNAPSE_PORT:-8008}/_matrix/client/v3/login" \
  -H 'Content-Type: application/json' \
  -d "{\"type\":\"m.login.password\",\"identifier\":{\"type\":\"m.id.user\",\"user\":\"${USER_LOCAL}\"},\"password\":\"${PW}\",\"initial_device_display_name\":\"alert-relay\"}")"
echo "$RESP" | grep -o '"access_token":"[^"]*"' || { echo "로그인 실패: $RESP"; exit 1; }
echo "위 값을 .env 의 MATRIX_ACCESS_TOKEN 에 넣으세요."
