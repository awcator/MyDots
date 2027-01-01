#!/usr/bin/env bash
# Local push-to-talk: hold key → record → whisper.cpp (offline) → type into focused window + Enter.
# Usage: ptt.sh start | stop | toggle     Deps: whisper-cli, arecord, xdotool
set -uo pipefail
D=${CLAUDE_VOICE_DIR:-$HOME/.local/share/claude-voice}
MODEL=${CLAUDE_VOICE_MODEL:-$D/ggml-small.en.bin}
[ -f "$MODEL" ] || MODEL=$D/ggml-base.en.bin
PIDF=$D/rec.pid; RAW=$D/rec.raw.wav; WAV=$D/rec.wav
CH=${CLAUDE_VOICE_CHANNELS:-4}   # laptop mic array is 4ch; ch1 alone is near-silent
mkdir -p "$D"
exec 9>"$D/ptt.lock"; flock 9   # serialize fast start/stop from key taps

start_rec() {
    if [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null; then exit 0; fi
    pkill -f "arecord .*$RAW" 2>/dev/null
    rm -f "$PIDF"
    [ -f "$MODEL" ] || { notify-send "Voice" "model missing: $MODEL" 2>/dev/null; exit 1; }
    pkill -f claude-voice-tts 2>/dev/null; pkill -x paplay 2>/dev/null; pkill -x piper 2>/dev/null
    rm -f "$HOME/.claude/voice-speaking" "${TMPDIR:-/tmp}/claude-voice-tts.wav"
    arecord -q -f S16_LE -r 16000 -c "$CH" -d 120 "$RAW" & echo $! > "$PIDF"
    echo "$(date +%T) start ch=$CH" >> "$D/ptt.log"
    notify-send -t 700 "🎙 recording" "" 2>/dev/null
}

stop_rec() {
    PID=$(cat "$PIDF" 2>/dev/null || true)
    [ -n "$PID" ] && kill -INT "$PID" 2>/dev/null
    for _ in $(seq 50); do [ -z "$PID" ] || ! kill -0 "$PID" 2>/dev/null && break; sleep 0.02; done
    pkill -f "arecord .*$RAW" 2>/dev/null   # catch orphaned arecord from a raced/instant tap
    rm -f "$PIDF"
    [ -s "$RAW" ] || exit 0
    sox "$RAW" -c 1 "$WAV" >/dev/null 2>&1 || mv "$RAW" "$WAV"
    BIN=$D/whisper.cpp/build-cuda/bin/whisper-cli
    [ -x "$BIN" ] || BIN=$(command -v whisper-cli || command -v whisper-cpp || command -v whisper || true)
    [ -n "$BIN" ] || BIN=$D/whisper.cpp/build/bin/whisper-cli
    [ -x "$BIN" ] || { notify-send "Voice" "whisper-cli not found" 2>/dev/null; exit 1; }
    "$BIN" -m "$MODEL" -f "$WAV" -nt -otxt -of "$D/out" -l en -t 8 >/dev/null 2>&1
    TXT=$(tr '\n' ' ' < "$D/out.txt" 2>/dev/null | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')
    rm -f "$D/out.txt" "$WAV" "$RAW"
    echo "$(date +%T) txt: ${TXT:-<empty>}" >> "$D/ptt.log"
    case "$TXT" in ""|"["*"]"|"("*")") exit 0 ;; esac
    printf '%s' "$TXT" > "$D/last-text"
    source "$HOME/.claude/voice/deliver.sh"
    deliver "$TXT" 1
    touch "$HOME/.claude/voice-turn"   # speak this one reply even if live mode is off
    notify-send -t 2500 "🗣 sent" "$TXT" 2>/dev/null
}

case "${1:-toggle}" in
    start)  start_rec ;;
    stop)   stop_rec ;;
    *)      if [ -f "$PIDF" ]; then stop_rec; else start_rec; fi ;;
esac
