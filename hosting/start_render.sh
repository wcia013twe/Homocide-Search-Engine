#!/usr/bin/env bash
set -euo pipefail

: "${DATABRICKS_HOST:?}" "${DATABRICKS_CLIENT_ID:?}" "${DATABRICKS_CLIENT_SECRET:?}"
: "${HR_LAKEBASE_ENDPOINT:?}" "${PGHOST:?}" "${PGDATABASE:?}" "${PGUSER:?}"
: "${HR_RESEARCH_WORKER_JOB_ID:?}" "${HR_RESEARCH_MODEL_ENDPOINT:?}"
: "${HR_SEARCH_AUDIT_WAREHOUSE_ID:?}" "${HR_SEARCH_AUDIT_VOLUME:?}"

if [[ ! -r /etc/secrets/secrets.toml ]]; then
    echo "Add the Streamlit secrets.toml secret file in Render." >&2
    exit 1
fi
ln -sfn /etc/secrets/secrets.toml .streamlit/secrets.toml
exec python -m research_app.web_server --server.address 0.0.0.0 --server.port "${PORT:?}"
