#!/bin/sh
# 최초 초기화 때만 실행됩니다. synapse DB 는 POSTGRES_DB 로 이미 생성됨.
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<EOSQL
CREATE DATABASE kakaobridge
  ENCODING 'UTF8' LC_COLLATE='C' LC_CTYPE='C'
  TEMPLATE template0 OWNER "$POSTGRES_USER";
EOSQL
