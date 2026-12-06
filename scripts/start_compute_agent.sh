#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
umask 077
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 TOKENIZERS_PARALLELISM=false
export CUDA_VISIBLE_DEVICES="${CUDA_VISIBLE_DEVICES:-0}"
: "${LLMCLOUD_SERVER:?Set LLMCLOUD_SERVER to the HTTPS site origin}"
: "${LLMCLOUD_AGENT_DIR:?Set a private Agent directory on the mounted data disk}"
: "${LLMCLOUD_GPU_LOCK_DIR:?Set the shared per-GPU lock directory}"
: "${HF_HUB_CACHE:?Set the prepared Hugging Face Hub cache directory}"
exec uv run --locked --no-dev --extra training python -m worker.remote_agent \
  --server "$LLMCLOUD_SERVER" --state-dir "$LLMCLOUD_AGENT_DIR" \
  --gpu-lock-dir "$LLMCLOUD_GPU_LOCK_DIR" --cache-dir "$HF_HUB_CACHE" "${1:-run}"
