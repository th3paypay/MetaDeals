#!/usr/bin/env bash
# Benchmark Qwen3.8 Flash Next (Mia's TensorFold recipe) as Card Scout's local model, safely:
#  - stops Card Scout's own vlm first (Flash Next needs most of the Spark's memory)
#  - starts Flash Next with thinking off and a small window (card reads are short), behind a random API key
#  - a watchdog stops Flash Next if MemAvailable drops under 10 GiB (running out of unified memory freezes the Spark)
#  - runs the raw-model and full-pipeline benchmarks, then restores the previous setup
# Usage: scripts/flashnext_bench.sh <recipe-dir> <cardscout-device-token>
set -euo pipefail
RECIPE=$1; TOKEN=$2
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PY=${PY:-python3}
KEY=$(python3 -c 'import secrets;print(secrets.token_urlsafe(24))')
cd "$ROOT"
docker compose stop vlm
cleanup() {
  kill "${WD:-0}" 2>/dev/null || true
  (cd "$RECIPE" && ./stop.sh) || docker stop qwen38-flash-next-tf || true
  sed -i '/^# flashnext-bench$/,$d' "$ROOT/.env"
  docker compose up -d vlm api >/dev/null
}
trap cleanup EXIT
( while sleep 5; do
    avail=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo)
    echo "$(date +%T) MemAvailable ${avail} GiB" >> "$ROOT/eval/flashnext-mem.log"
    if (( avail < 10 )); then echo "WATCHDOG: ${avail} GiB left, stopping Flash Next" | tee -a "$ROOT/eval/flashnext-mem.log"
      docker stop qwen38-flash-next-tf; fi
  done ) & WD=$!
(cd "$RECIPE" && MODEL_REVISION=b9ce18a6887e18c089fdea8509a33e63429a3300 THINKING=0 PARALLEL=2 CONTEXT=32768 \
   TENSORFOLD_API_KEY="$KEY" ./start.sh) || echo "(the recipe's smoke test sends no API key, so a 401 there is expected)"
for i in $(seq 1 60); do
  curl -sf -H "Authorization: Bearer $KEY" http://127.0.0.1:8888/v1/models >/dev/null && break
  docker ps --format '{{.Names}}' | grep -qx qwen38-flash-next-tf || { echo "Flash Next is not running"; exit 1; }
  sleep 5
done
curl -sf -H "Authorization: Bearer $KEY" http://127.0.0.1:8888/v1/models >/dev/null || { echo "Flash Next did not answer"; exit 1; }
# point Card Scout at it for the pipeline benchmark
printf '# flashnext-bench\nLOCAL_VLM_URL=http://host.docker.internal:8888/v1\nLOCAL_VLM_MODEL=Qwen3.8-Flash-Next\nLOCAL_VLM_API_KEY=%s\n' "$KEY" >> .env
docker compose up -d api >/dev/null; sleep 6
$PY scripts/vlm_eval.py run --endpoint http://127.0.0.1:8888/v1 --model Qwen3.8-Flash-Next --label qwen3.8-flash-next-nvfp4 --api-key "$KEY"
$PY scripts/vlm_eval.py pipeline --token "$TOKEN" --label qwen3.8-flash-next-nvfp4
echo "min MemAvailable during run: $(awk '{print $3}' eval/flashnext-mem.log | sort -n | head -1) GiB"
