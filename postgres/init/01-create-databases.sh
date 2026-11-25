#!/bin/sh
# 只在 PostgreSQL 資料夾第一次建立時執行一次。
# 建立：LiteLLM 與 Open WebUI 各自的資料庫與帳號，以及儀表板的唯讀帳號。
# 儀表板能讀哪些「表」由 scripts/grant-dashboard-readonly.ps1 在服務第一次啟動後授權
#（那時候表才存在），而且只授權花費紀錄與群組，不授權對話內容。
# 注意：不要加 set -u，這個檔案可能被官方 entrypoint 以 source 方式執行。

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v litellm_pw="$LITELLM_DB_PASSWORD" \
  -v openwebui_pw="$OPENWEBUI_DB_PASSWORD" \
  -v dashboard_pw="$DASHBOARD_DB_PASSWORD" <<'EOSQL'
CREATE ROLE litellm LOGIN PASSWORD :'litellm_pw';
CREATE ROLE openwebui LOGIN PASSWORD :'openwebui_pw';
CREATE ROLE dashboard_ro LOGIN PASSWORD :'dashboard_pw';

CREATE DATABASE litellm OWNER litellm;
CREATE DATABASE openwebui OWNER openwebui;

REVOKE ALL ON DATABASE litellm FROM PUBLIC;
REVOKE ALL ON DATABASE openwebui FROM PUBLIC;
GRANT CONNECT ON DATABASE litellm TO dashboard_ro;
GRANT CONNECT ON DATABASE openwebui TO dashboard_ro;

-- 儀表板帳號一律唯讀
ALTER ROLE dashboard_ro SET default_transaction_read_only = on;

\connect litellm
GRANT USAGE ON SCHEMA public TO dashboard_ro;

\connect openwebui
GRANT USAGE ON SCHEMA public TO dashboard_ro;
EOSQL
