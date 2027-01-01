#!/usr/bin/env bash
# Claude Code Stop hook: speak the reply locally with Piper when TTS is on (~/.claude/voice-on).
set -uo pipefail
ONE_SHOT=""
if [ ! -f "$HOME/.claude/voice-on" ]; then
    [ -f "$HOME/.claude/voice-turn" ] || exit 0
    ONE_SHOT=1   # PTT asked for this reply to be spoken; consume it
fi
[ -n "$ONE_SHOT" ] && rm -f "$HOME/.claude/voice-turn"
touch "$HOME/.claude/voice-done"   # marks "reply finished" for hands-free loop
IN=$(cat)
TXT=$(printf '%s' "$IN" | jq -r '.last_assistant_message // empty' 2>/dev/null)
[ -n "$TXT" ] || exit 0
# Stop the progress narrator (and any update it is speaking) before the final reply.
pkill -f 'voice/narrator.py run' 2>/dev/null || true
pkill -f 'voice/higgs-tts.py speak' 2>/dev/null || true
pkill -KILL -x paplay 2>/dev/null || true
# drop fenced code blocks; keep short inline-code words (<=50 chars, e.g. CLAUDE_VOICE_MAX_CHARS) and drop long inline code
TXT=$(printf '%s' "$TXT" | sed '/^[[:space:]]*```/,/^[[:space:]]*```/d' \
    | perl -CSD -0pe 's/`([^`]*)`/length($1) > 50 ? "" : chr(96).$1.chr(96)/ge' \
    | sed -e 's/^[[:space:]]*>[[:space:]]*//' -e 's/\[\([^]]*\)\]([^)]*)/\1/g' -e 's/[*#]/ /g' | tr -s ' \n' ' ')
# Piper-era 900-char cap cut long replies mid-sentence; allow long replies and cut at a sentence end if needed.
MAXCH=${CLAUDE_VOICE_MAX_CHARS:-10000}
if [ ${#TXT} -gt "$MAXCH" ]; then
    CUT="${TXT:0:$MAXCH}"
    if [[ "$CUT" =~ ^(.*[.!?])[[:space:]] ]]; then
        TXT="${BASH_REMATCH[1]}…"
    else
        TXT="${CUT}…"
    fi
fi

# When several Claude sessions are active, say which conversation this reply is from.
PREFIX=$(printf '%s' "$IN" | python3 "$HOME/.claude/voice/session_context.py" prefix 2>/dev/null || true)
[ -n "$PREFIX" ] && TXT="${PREFIX}${TXT}"

EC=${CLAUDE_VOICE_SINK:-claude_ec_sink}
pactl list short sinks 2>/dev/null | grep -q "$EC" || pactl load-module module-echo-cancel \
    source_name=claude_ec_source sink_name=$EC aec_method=webrtc use_master_format=1 >/dev/null 2>&1
pactl set-sink-mute "$EC" 0 2>/dev/null   # clear any pause-mute left by an interrupted reply

# Default voice: Higgs v3 (Monika clone, streaming server via higgs-tts.py).
# Use it only if the server is already up or there is enough free VRAM; else fall back to Piper.
SAY="$HOME/.claude/voice/higgs-tts.py"
HIGGS_OK=0
if [ -x "$SAY" ] && [ -f "${CLAUDE_VOICE_HIGGS_MODEL:-$HOME/tts-higgs/gguf/higgs-v3-tts-v2.gguf}" ]; then
    if (echo >/dev/tcp/127.0.0.1/${CLAUDE_VOICE_HIGGS_PORT:-9989}) 2>/dev/null; then
        HIGGS_OK=1
    else
        FREE=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | head -1 | cut -d. -f1 | tr -d ' ')
        [ -n "$FREE" ] && [ "$FREE" -ge "${CLAUDE_VOICE_HIGGS_MIN_FREE_MB:-5000}" ] && HIGGS_OK=1
    fi
fi
if [ "$HIGGS_OK" -eq 1 ]; then
    TF=$(mktemp "${TMPDIR:-/tmp}/claude-voice-tts.XXXXXX")
    printf '%s' "$TXT" > "$TF"
    setsid sh -c '"$1" speak --text-file "$2" >/dev/null 2>&1; rm -f "$HOME/.claude/voice-speaking"' \
        _ "$SAY" "$TF" >/dev/null 2>&1 &
    exit 0
fi

# Fallback: Piper (fast CPU, flat) if Higgs files are unavailable.
touch "$HOME/.claude/voice-speaking"
VOICE=${CLAUDE_VOICE_PIPER_VOICE:-$HOME/.local/share/claude-voice/voices/en_US-lessac-medium.onnx}
PIPER=${CLAUDE_VOICE_PIPER:-$HOME/.local/bin/piper}
WAV=$HOME/.local/share/claude-voice/last-tts.wav   # kept so a barge can replay it
[ -x "$PIPER" ] && [ -f "$VOICE" ] || { rm -f "$HOME/.claude/voice-speaking"; exit 0; }
TXT=$(printf '%s' "$TXT" | tr -d '`' | tr '_' ' ')
setsid sh -c 'printf "%s" "$1" | "$2" --model "$3" --output_file "$4" >/dev/null 2>&1 && {
    paplay --device="$6" --volume=${CLAUDE_VOICE_TTS_VOLUME:-39321} "$4" 2>/dev/null & echo $! > "$5"; wait $!
}; rm -f "$5" "$HOME/.claude/voice-speaking"' \
    _ "$TXT" "$PIPER" "$VOICE" "$WAV" "$HOME/.claude/voice-tts.pid" "$EC" &
exit 0
