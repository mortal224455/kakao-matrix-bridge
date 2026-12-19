#!/usr/bin/env bash
# Matrix 계정 생성 (대화형). 관리자 여부를 물어보면 본인 계정은 yes.
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose exec synapse register_new_matrix_user -c /data/homeserver.yaml http://localhost:8008
