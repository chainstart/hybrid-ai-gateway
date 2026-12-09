#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

if [[ -f .env ]]; then
  set -a
  source .env
  set +a
fi

export PYTHONPATH="$repo_root${PYTHONPATH:+:$PYTHONPATH}"
export LITELLM_MASTER_KEY="${LITELLM_MASTER_KEY:-sk-hybrid-dev-master}"
export LOCAL_LLM_BASE_URL="${LOCAL_LLM_BASE_URL:-http://127.0.0.1:8000/v1}"
export LOCAL_LLM_API_KEY="${LOCAL_LLM_API_KEY:-local-dev-key}"
export LOCAL_LLM_MODEL="${LOCAL_LLM_MODEL:-openai/qwen3.5-9b-q4_k_m-local}"

exec "$repo_root/.venv/bin/litellm" \
  --config "$repo_root/config/litellm_config.yaml" \
  --host "${GW_HOST:-127.0.0.1}" \
  --port "${GW_PORT:-4000}"
