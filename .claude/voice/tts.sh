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
# drop fenced code, inline code, markdown noise
TXT=$(printf '%s' "$TXT" | sed '/^[[:space:]]*```/,/^[[:space:]]*```/d' \
    | sed -e 's/`[^`]*`//g' -e 's/\[\([^]]*\)\]([^)]*)/\1/g' -e 's/[*_#>|]/ /g' | tr -s ' \n' ' ')
[ ${#TXT} -gt 900 ] && TXT="${TXT:0:900}…"

VOICE=${CLAUDE_VOICE_PIPER_VOICE:-$HOME/.local/share/claude-voice/voices/en_US-lessac-medium.onnx}
PIPER=${CLAUDE_VOICE_PIPER:-$HOME/.local/bin/piper}
WAV=$HOME/.local/share/claude-voice/last-tts.wav   # kept so a barge can replay it
[ -x "$PIPER" ] && [ -f "$VOICE" ] || exit 0
# play through the echo-cancel sink so live mode cancels our own voice from the mic
EC=claude_ec_sink
pactl list short sinks 2>/dev/null | grep -q "$EC" || pactl load-module module-echo-cancel \
    source_name=claude_ec_source sink_name=$EC aec_method=webrtc use_master_format=1 >/dev/null 2>&1
pactl set-sink-mute $EC 0 2>/dev/null   # clear any pause-mute left by an interrupted reply
touch "$HOME/.claude/voice-speaking"
setsid sh -c 'printf "%s" "$1" | "$2" --model "$3" --output_file "$4" >/dev/null 2>&1 && {
    paplay --device="$6" --volume=${CLAUDE_VOICE_TTS_VOLUME:-39321} "$4" 2>/dev/null & echo $! > "$5"; wait $!
}; rm -f "$5" "$HOME/.claude/voice-speaking"' \
    _ "$TXT" "$PIPER" "$VOICE" "$WAV" "$HOME/.claude/voice-tts.pid" "$EC" &
exit 0
