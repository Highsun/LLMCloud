#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
umask 077
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 TOKENIZERS_PARALLELISM=false
export CUDA_VISIBLE_DEVICES="${CUDA_VISIBLE_DEVICES:-0}"

mode="${1:-run}"
if [[ "$mode" == connect ]]; then
  LLMCLOUD_SERVER="${2:-${LLMCLOUD_SERVER:-}}"
  LLMCLOUD_SERVER="${LLMCLOUD_SERVER%/}"
  if [[ $# -gt 2 || "$LLMCLOUD_SERVER" != https://* ]]; then
    printf 'Usage: bash scripts/start_compute_agent.sh connect https://your-llmcloud-site\n' >&2
    exit 2
  fi
  gpu_data="${XDG_DATA_HOME:-$HOME/.local/share}/llmcloud"
  if [[ -z "${LLMCLOUD_AGENT_DIR:-}" ]]; then
    site_key="$(printf '%s' "$LLMCLOUD_SERVER" | sha256sum)"
    LLMCLOUD_AGENT_DIR="$gpu_data/agents/${site_key%% *}"
  fi
  LLMCLOUD_GPU_LOCK_DIR="${LLMCLOUD_GPU_LOCK_DIR:-$gpu_data/gpu-locks}"
else
  : "${HF_HUB_CACHE:?Set the prepared Hugging Face Hub cache directory}"
fi

: "${LLMCLOUD_SERVER:?Set LLMCLOUD_SERVER to the HTTPS site origin}"
: "${LLMCLOUD_AGENT_DIR:?Set a private Agent directory on the mounted data disk}"
: "${LLMCLOUD_GPU_LOCK_DIR:?Set the shared per-GPU lock directory}"
agent=(uv run --locked --no-dev --extra training python -m worker.remote_agent
  --server "$LLMCLOUD_SERVER" --state-dir "$LLMCLOUD_AGENT_DIR" \
  --gpu-lock-dir "$LLMCLOUD_GPU_LOCK_DIR")
if [[ -n "${HF_HUB_CACHE:-}" ]]; then
  agent+=(--cache-dir "$HF_HUB_CACHE")
fi

if [[ "$mode" == connect ]]; then
  if [[ ! -f "$LLMCLOUD_AGENT_DIR/credentials.json" ]]; then
    printf 'Generate a node binding code in the GPU console when the prompt appears.\n'
    "${agent[@]}" enroll
  fi
  mode=run
fi
exec "${agent[@]}" "$mode"
