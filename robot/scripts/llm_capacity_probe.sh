#!/bin/bash
# Bounded local-LLM capacity probe for the Pi 4.
#
# Loads the configured model with a deliberately small context and keeps a
# watcher that evicts it the moment the machine runs short of RAM, so a
# measurement can never take the robot down. Read-only w.r.t. the robot: it
# talks to Ollama only, never to /dev/ttyACM0.
set -u

MODEL="${MODEL:-qwen2.5vl:3b}"
NUM_CTX="${NUM_CTX:-1024}"
NUM_PREDICT="${NUM_PREDICT:-24}"
KEEP_ALIVE="${KEEP_ALIVE:-25}"
FLOOR_KB="${FLOOR_KB:-450000}"          # evict below ~440 MB available
API="http://127.0.0.1:11434"

evict() {
  curl -s -m 15 "$API/api/generate" \
    -d "{\"model\":\"$MODEL\",\"keep_alive\":0}" >/dev/null 2>&1
}

avail_kb() { awk '/MemAvailable/{print $2}' /proc/meminfo; }

sample() {
  local rss
  rss=$(ps -eo rss,comm | awk '/llama-server|ollama runner/{s+=$1} END{print s+0}')
  printf '%s avail=%sMB llamaRSS=%sMB\n' "$(date +%H:%M:%S)" \
    "$(( $(avail_kb) / 1024 ))" "$(( rss / 1024 ))"
}

WATCHED=1
(
  while [ "$WATCHED" -eq 1 ]; do
    if [ "$(avail_kb)" -lt "$FLOOR_KB" ]; then
      echo "$(date +%H:%M:%S) GUARD FIRED at avail=$(( $(avail_kb) / 1024 ))MB -> evict"
      evict
    fi
    sleep 2
  done
) &
GUARD_PID=$!

echo "=== before ==="
sample

echo "=== generate (model=$MODEL num_ctx=$NUM_CTX num_predict=$NUM_PREDICT keep_alive=$KEEP_ALIVE) ==="
START=$(date +%s)
RESP=$(curl -s -m 300 "$API/api/generate" -d "{
  \"model\": \"$MODEL\",
  \"prompt\": \"Answer in one word: what colour is a clear sky?\",
  \"stream\": false,
  \"keep_alive\": $KEEP_ALIVE,
  \"options\": {\"num_ctx\": $NUM_CTX, \"num_predict\": $NUM_PREDICT, \"temperature\": 0}
}")
RC=$?
END=$(date +%s)
echo "curl rc=$RC wall=$((END-START))s"
echo "$RESP" | head -c 900
echo

echo "=== after ==="
sample
WATCHED=0
kill "$GUARD_PID" 2>/dev/null
evict
sleep 3
echo "=== evicted ==="
sample
