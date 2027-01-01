#!/usr/bin/env bash
# Hands-free conversation with barge-in: listens while it talks; your voice pauses the
# reply, a real sentence interrupts it, a blip resumes it.
# Usage: loop.sh start | stop | toggle | run | probe
set -uo pipefail
D=${CLAUDE_VOICE_DIR:-$HOME/.local/share/claude-voice}
MODEL=${CLAUDE_VOICE_MODEL:-$D/ggml-large-v3-turbo.bin}   # large-v3-turbo on GPU: ~1.4s for 40s audio, beats medium.en on accuracy
[ -f "$MODEL" ] || MODEL=$D/ggml-medium.en.bin
[ -f "$MODEL" ] || MODEL=$D/ggml-small.en.bin
[ -f "$MODEL" ] || MODEL=$D/ggml-base.en.bin
TH=${CLAUDE_VOICE_TH:-0.012}        # RMS fallback threshold if Silero VAD state is stale
RATE=16000; CH=2; BPS=2
EC_SRC=claude_ec_source; EC_SINK=claude_ec_sink
PIDF=$D/loop.pid; WID=$D/widget.pid; STATE=$D/state; WAV=$D/live.wav; LOG=$D/ptt.log
WPY=${CLAUDE_VOICE_WIDGET:-$HOME/.claude/voice/widget.py}
BIN=$D/whisper.cpp/build-cuda/bin/whisper-cli   # CUDA build (RTX 5000 Ada): ~1s medium vs ~5s CPU
[ -x "$BIN" ] || BIN=$(command -v whisper-cli || command -v whisper-cpp || true)
[ -n "$BIN" ] || BIN=$D/whisper.cpp/build/bin/whisper-cli
VADPID=$D/vad.pid; VADST=$D/vad.json; VADPY=$HOME/.claude/voice/vad.py
EOUPID=$D/eou.pid; EOUPY=$HOME/.claude/voice/eou.py
VENV=${CLAUDE_VOICE_VENV:-$D/venv}
mkdir -p "$D"
CAP_SAMPLES=0; CAP_BARGE=0; CAP_WORKING=0

start_vad() {
    ensure_ec
    { [ -f "$VADPID" ] && kill -0 "$(cat "$VADPID")" 2>/dev/null; } && return 0
    [ -x "$VENV/bin/python" ] && [ -f "$VADPY" ] || return 0
    setsid sh -c 'export PULSE_SOURCE="$1"; arecord -q -D pulse -f S16_LE -r 16000 -c 1 -t raw 2>/dev/null | VAD_STATE="$4" "$2" "$3"' \
        _ "$EC_SRC" "$VENV/bin/python" "$VADPY" "$VADST" >/dev/null 2>&1 &
    echo $! > "$VADPID"
}

stop_vad() {
    [ -f "$VADPID" ] && kill -TERM -- "-$(cat "$VADPID")" 2>/dev/null
    rm -f "$VADPID" "$VADST"
}

start_eou() {
    { [ -f "$EOUPID" ] && kill -0 "$(cat "$EOUPID")" 2>/dev/null; } && return 0
    [ -x "$VENV/bin/python" ] && [ -f "$EOUPY" ] && [ -f "$D/smart-turn-v3.2-cpu.onnx" ] || return 0
    setsid "$VENV/bin/python" "$EOUPY" >/dev/null 2>&1 &
    echo $! > "$EOUPID"
}

stop_eou() {
    [ -f "$EOUPID" ] && kill -TERM -- "-$(cat "$EOUPID")" 2>/dev/null
    rm -f "$EOUPID" "$D/eou.req" "$D/eou.res"
}

# returns 0 if the buffered turn sounds like a finished thought
eou_complete() {
    [ -f "$EOUPID" ] || return 1
    sox -t raw -r $RATE -c $CH -e signed -b 16 "$1" -r 16000 -c 1 "$D/eou.wav" 2>/dev/null || return 1
    rm -f "$D/eou.res"
    printf '%s' "$D/eou.wav" > "$D/eou.req"
    for _ in $(seq 15); do [ -f "$D/eou.res" ] && break; sleep 0.04; done
    p=$(cat "$D/eou.res" 2>/dev/null || echo 0)
    rm -f "$D/eou.wav"
    awk -v p="$p" 'BEGIN{exit !(p>=0.6)}'
}

stop_tts() {
    pkill -KILL -f claude-voice-tts 2>/dev/null
    pkill -KILL -f 'voice/higgs-tts.py speak' 2>/dev/null
    pkill -KILL -f 'voice/narrator.py run' 2>/dev/null
    pkill -KILL -x paplay 2>/dev/null
    pkill -KILL -x piper 2>/dev/null
    pactl set-sink-mute "$EC_SINK" 0 2>/dev/null
    CAP_PAUSED=0
    rm -f "$HOME/.claude/voice-speaking" "$HOME/.claude/voice-tts.pid"
}

beep() {   # short cue that the assistant started listening
    [ -f "$D/beep.wav" ] || return 0
    setsid paplay --volume=${CLAUDE_VOICE_BEEP_VOLUME:-49152} "$D/beep.wav" >/dev/null 2>&1 &
}

# user started speaking while a reply is playing: silence TTS at once (mute sink + freeze paplay)
pause_tts() {
    [ -f "$HOME/.claude/voice-speaking" ] || return 0
    [ "${CAP_PAUSED:-0}" -eq 1 ] && return 0
    CAP_PAUSED=1
    pactl set-sink-mute "$EC_SINK" 1 2>/dev/null
    local p; p=$(cat "$HOME/.claude/voice-tts.pid" 2>/dev/null)
    [ -n "$p" ] && kill -STOP "$p" 2>/dev/null
    echo "$(date +%T.%3N) tts paused" >> "$LOG"
}

# capture turned out to be a blip: continue the reply where it stopped
resume_tts() {
    [ "${CAP_PAUSED:-0}" -eq 1 ] || return 0
    CAP_PAUSED=0
    pactl set-sink-mute "$EC_SINK" 0 2>/dev/null
    local p; p=$(cat "$HOME/.claude/voice-tts.pid" 2>/dev/null)
    [ -n "$p" ] && kill -CONT "$p" 2>/dev/null
    echo "$(date +%T.%3N) tts resumed" >> "$LOG"
}

# a barge that turned out to be noise: replay the last spoken reply from its saved audio
replay_tts() {
    [ -s "$D/last-tts.wav" ] || return 0
    touch "$HOME/.claude/voice-speaking"
    setsid sh -c 'paplay --device="$2" --volume=${CLAUDE_VOICE_TTS_VOLUME:-39321} "$1" 2>/dev/null & echo $! > "$3"; wait $!; rm -f "$3" "$HOME/.claude/voice-speaking"' \
        _ "$D/last-tts.wav" "$EC_SINK" "$HOME/.claude/voice-tts.pid" &
}

reject_capture() {
    if [ "${CAP_PAUSED:-0}" -eq 1 ]; then resume_tts
    elif [ "$CAP_BARGE" -eq 1 ]; then replay_tts
    fi
    rm -f "$D/barge" "$D/partial"
}

ensure_ec() {
    if ! pactl list short sources 2>/dev/null | grep -q "$EC_SRC"; then
        pactl load-module module-echo-cancel source_name="$EC_SRC" sink_name="$EC_SINK" \
            aec_method=webrtc rate=24000 channels=1 >/dev/null 2>&1
    fi
    # Far-field pickup: raise hardware mic to 90% (about +6.5 dB vs 70%) and keep
    # the echo-cancel source at 0 dB so ambient noise isn't over-amplified.
    pactl set-source-volume @DEFAULT_SOURCE@ 90% >/dev/null 2>&1 || true
    pactl set-source-volume "$EC_SRC" 100% >/dev/null 2>&1 || true
}

source "$HOME/.claude/voice/deliver.sh"

# whisper-cli systematically mishears "sudo" as "psu demo"/"pseudo" with this mic; fix the common ones.
fix_text() {
    sed -E -e 's/\b[Pp]su[ -]?(demo|do|dough|doh)\b/sudo/g' \
           -e 's/\b[Pp]seudo\b/sudo/g' \
           -e 's/\b[Ss](oo|ue|ew)[ -]?(do|dough|doh)\b/sudo/g' \
           -e 's/\b[Ss](udu|udoh|udo)\b/sudo/g' \
           -e 's/ +/ /g' -e 's/^ //'
}
STT_PROMPT=${CLAUDE_VOICE_PROMPT:-"Developer terminal commands and names: sudo, tmux, ls, cd, cat, grep, git, ssh, docker, npm, pip, python, pacman, yay, systemctl, journalctl, chmod, mkdir, rm, kill, ps aux, curl, vim, opts, config."}

# Live partial transcript: re-run whisper on the speech captured so far, in the background,
# writing "$D/partial" for the floating text box to show while you are still talking.
PARPID=""
stop_partial() {
    [ -n "$PARPID" ] || return 0
    pkill -KILL -P "$PARPID" 2>/dev/null; kill -KILL "$PARPID" 2>/dev/null
    PARPID=""
}
partial_whisper() {   # $1 = byte offset in live.raw where speech started
    { [ -n "$PARPID" ] && kill -0 "$PARPID" 2>/dev/null; } && return 0
    local off=$1
    tail -c "+$(( off + 1 ))" "$D/live.raw" 2>/dev/null > "$D/partial.raw"
    [ "$(stat -c %s "$D/partial.raw" 2>/dev/null || echo 0)" -ge $(( RATE * CH * BPS / 2 )) ] || return 0
    sox -t raw -r $RATE -c $CH -e signed -b 16 "$D/partial.raw" -c 1 "$D/partial.wav" 2>/dev/null || return 0
    local pm=$D/ggml-small.en.bin; [ -f "$pm" ] || pm=$D/ggml-base.en.bin; [ -f "$pm" ] || pm=$MODEL   # small.en on GPU: fast live partial
    (
        nice -n 15 "$BIN" -m "$pm" -f "$D/partial.wav" -nt -otxt -of "$D/partial.out" -l en -t 4 >/dev/null 2>&1
        TXT=$(tr '\n' ' ' < "$D/partial.out.txt" 2>/dev/null | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' | fix_text)
        case "$TXT" in ""|"["*"]"|"("*")") ;; *)
            printf '%s' "$TXT" > "$D/partial.tmp" && mv -f "$D/partial.tmp" "$D/partial";;
        esac
    ) &
    PARPID=$!
}

# Record continuously from the echo-cancelled mic, poll 0.5s windows, stop after ~1.2s quiet.
# On first speech, if a reply is playing, pause it (barge-in). Returns 0 if speech captured.
capture() {
    local RAW=$D/live.raw CHUNK=$D/chunk.raw BLK=$(( RATE * CH * BPS / 4 )) MAXLEN=$(( RATE * CH * BPS * ${CLAUDE_VOICE_MAX_SPEECH_S:-0} ))
    local speech=0 quiet=0 start=0 sz rms PARLAST=0 quiet_since="" vrun=0 onset=0
    CAP_SAMPLES=0; CAP_BARGE=0; CAP_WORKING=0; CAP_PAUSED=0
    stop_partial
    rm -f "$RAW" "$CHUNK" "$WAV" "$D/barge" "$D/partial" "$D/partial.tmp" "$D/partial.raw" "$D/partial.wav" "$D/partial.out.txt"
    printf 'idle 0\n' > "$STATE"
    PULSE_SOURCE="$EC_SRC" arecord -q -D pulse -f S16_LE -r $RATE -c $CH -t raw "$RAW" 2>>"$D/arecord.log" & APID=$!
    echo "$(date +%T.%3N) arecord start pid=$APID" >> "$D/cap.log"
    while kill -0 "$APID" 2>/dev/null; do
        sleep 0.125
        sz=$(stat -c %s "$RAW" 2>/dev/null || echo 0)
        [ "$sz" -ge "$BLK" ] || continue
        tail -c "$BLK" "$RAW" > "$CHUNK"
        rms=$(sox -t raw -r $RATE -c $CH -e signed -b 16 "$CHUNK" -n stat 2>&1 | awk '/RMS     amplitude/{print $3}')
        # Silero VAD decides voiced/unvoiced; fall back to RMS if the sidecar isn't up
        prob=""; vts=0; vlevel=$rms
        if [ -f "$VADST" ]; then
            prob=$(jq -r '.prob // empty' "$VADST" 2>/dev/null)
            vts=$(jq -r '.t // 0' "$VADST" 2>/dev/null)
            vlevel=$(jq -r '.rms // 0' "$VADST" 2>/dev/null)
        fi
        if [ -n "$prob" ] && awk -v a="$(date +%s.%N)" -v b="$vts" 'BEGIN{exit !(a-b<0.6)}'; then
            # hysteresis: hard to start a turn, easy to continue one (soft words keep it alive)
            if [ "$speech" -eq 1 ]; then
                pt=${CLAUDE_VOICE_PROB_CONTINUE:-0.10}
            else
                pt=${CLAUDE_VOICE_PROB_START:-0.25}
                [ -f "$HOME/.claude/voice-speaking" ] && pt=${CLAUDE_VOICE_PROB_SPEAKING:-0.18}
            fi
            voiced=$(awk -v p="$prob" -v t="$pt" 'BEGIN{print (p>=t)?1:0}')
        else
            voiced=$(awk -v m="$rms" -v t="$TH" 'BEGIN{print (m>t)?1:0}')
        fi
        # TTS playback guard: AEC needs a moment to converge (~0.7s) and leaves a small residual;
        # ignore that short window. Loud near-end speech can bypass the normal VAD threshold,
        # but only when VAD also sees speech-like audio (keyboard clicks give a low VAD prob).
        spk_on=0
        if [ -f "$HOME/.claude/voice-speaking" ]; then
            tpid=$(cat "$HOME/.claude/voice-tts.pid" 2>/dev/null || true)
            if [ -n "$tpid" ] && kill -0 "$tpid" 2>/dev/null; then
                spk_on=1
            else
                rm -f "$HOME/.claude/voice-speaking" "$HOME/.claude/voice-tts.pid"   # stale marker
            fi
        fi
        loud=0; fast=0
        if [ "$spk_on" -eq 1 ] && [ "$speech" -eq 0 ] && [ -n "$prob" ]; then
            if awk -v p="$prob" -v t="${CLAUDE_VOICE_PROB_FAST:-0.55}" 'BEGIN{exit !(p>=t)}'; then
                voiced=1; fast=1
            elif awk -v p="$prob" -v t="${CLAUDE_VOICE_PROB_LOUD:-0.10}" 'BEGIN{exit !(p>=t)}' \
                && awk -v m="${rms:-0}" -v t="${CLAUDE_VOICE_BARGE_RMS:-0.03}" 'BEGIN{exit !(m>=t)}'; then
                voiced=1; loud=1
            fi
        fi
        if [ "$voiced" -eq 1 ] && [ "$speech" -eq 0 ] && [ "$spk_on" -eq 1 ] && [ -n "$(find "$HOME/.claude/voice-speaking" -mmin -0.012 -print -quit 2>/dev/null)" ]; then
            # AEC grace window; only a real scream (>=0.06) may break through it.
            if [ "$loud" -eq 0 ] || ! awk -v m="${rms:-0}" -v t="${CLAUDE_VOICE_BARGE_HARD_RMS:-0.06}" 'BEGIN{exit !(m>=t)}'; then
                voiced=0
            fi
        fi
        minrms=${CLAUDE_VOICE_MIN_ONSET_RMS:-0.006}
        [ "$spk_on" -eq 1 ] && minrms=${CLAUDE_VOICE_MIN_ONSET_RMS_SPEAKING:-0.003}
        if [ "$voiced" -eq 1 ] && [ "$speech" -eq 0 ] && [ "$fast" -eq 0 ] && ! awk -v m="${rms:-0}" -v t="$minrms" 'BEGIN{exit !(m>=t)}'; then
            voiced=0
        fi
        if [ "$speech" -eq 1 ]; then printf 'listening %s\n' "${vlevel:-0}" > "$STATE"; else printf 'idle 0\n' > "$STATE"; fi
        if [ "$voiced" -eq 1 ]; then
            quiet_since=""
            if [ "$speech" -eq 0 ]; then
                # debounce onset: sharp transients (keyboard clicks, door bang) last 1 poll and are
                # ignored; only sustained voiced frames start a turn and pause playback.
                [ "$vrun" -eq 0 ] && onset=$(( sz > BLK*2 ? sz - BLK*2 : 0 ))
                vrun=$(( vrun + 1 ))
                onset_frames=${CLAUDE_VOICE_ONSET_FRAMES:-3}
                [ "$spk_on" -eq 1 ] && onset_frames=${CLAUDE_VOICE_ONSET_FRAMES_SPEAKING:-2}
                [ "$fast" -eq 1 ] && onset_frames=1
                if [ "$vrun" -ge "$onset_frames" ]; then
                    speech=1; start=$onset; CAP_SAMPLES=$vrun; PARLAST=0; quiet=0; vrun=0
                    pause_tts   # sustained speech: silence the reply
                    beep        # audible "listening" cue
                    if [ ! -f "$HOME/.claude/voice-speaking" ] && [ -f "$D/turn-start" ] && { [ ! -f "$HOME/.claude/voice-done" ] || [ ! "$HOME/.claude/voice-done" -nt "$D/turn-start" ]; }; then
                        CAP_WORKING=1   # confirmed speech will abort the work
                    fi
                fi
            fi
            if [ "$speech" -eq 1 ]; then
                pause_tts   # catches TTS that started after onset (piper synthesis race)
                quiet=0; CAP_SAMPLES=$(( CAP_SAMPLES + 1 ))
                if [ "$CAP_SAMPLES" -ge 3 ]; then
                    tnow=$(date +%s%3N)
                    if [ $(( tnow - PARLAST )) -ge 700 ]; then PARLAST=$tnow; partial_whisper "$start"; fi
                fi
            fi
        elif [ "$speech" -eq 1 ]; then
            quiet=$(( quiet + 1 ))
        else
            # Short blip while playback was pre-paused: resume the reply immediately.
            if [ "$CAP_PAUSED" -eq 1 ]; then resume_tts; fi
            vrun=0
        fi
        # confirmed interruption after ~0.5s of continuous speech — keys, fans and clicks get ignored.
        # TTS stays paused (not killed) until transcription decides: blip -> resume, real input -> stop.
        if [ "$speech" -eq 1 ] && [ "$CAP_BARGE" -eq 0 ] && [ "$CAP_SAMPLES" -ge 3 ] && [ -f "$HOME/.claude/voice-speaking" ]; then
            CAP_BARGE=1
            touch "$D/barge"   # flash "interrupted" once; don't keep refreshing it while the user talks
            echo "$(date +%T.%3N) barge rms=$rms paused=[$(cat "$HOME/.claude/voice-tts.pid" 2>/dev/null)]" >> "$LOG"
        fi
        # end of turn = real wall-clock pause. (Smart Turn v3.2 int8 here scores ~0.97 on
        # silence too, so it always said "complete" after ~1.7s; not used to cut anymore.)
        if [ "$speech" -eq 1 ] && [ "$voiced" -eq 0 ]; then
            [ -n "$quiet_since" ] || quiet_since=$(date +%s%3N)
            if [ $(( $(date +%s%3N) - quiet_since )) -ge ${CLAUDE_VOICE_END_SILENCE_MS:-8000} ]; then
                echo "$(date +%T.%3N) break reason=silence quiet_ms=$(( $(date +%s%3N) - quiet_since ))" >> "$D/cap.log"
                break
            fi
        fi
        # optional speech length cap (default 0 = unlimited; set CLAUDE_VOICE_MAX_SPEECH_S to enable)
        if [ "$MAXLEN" -gt 0 ] && [ "$speech" -eq 1 ] && [ $(( sz - start )) -ge "$MAXLEN" ]; then
            echo "$(date +%T.%3N) break reason=maxlen" >> "$D/cap.log"
            break
        fi
    done
    if kill -0 "$APID" 2>/dev/null; then ARC=alive; else ARC=died; fi
    kill -INT "$APID" 2>/dev/null; wait "$APID" 2>/dev/null
    echo "$(date +%T.%3N) capture end speech=$speech sz=$sz arecord=$ARC quiet_since=$quiet_since" >> "$D/cap.log"
    stop_partial
    rm -f "$CHUNK"
    [ "$speech" -eq 1 ] || { rm -f "$RAW"; return 1; }
    tail -c "+$(( start + 1 ))" "$RAW" > "$CHUNK" 2>/dev/null
    sox -t raw -r $RATE -c $CH -e signed -b 16 "$CHUNK" -c 1 "$WAV" gain -n -3 2>/dev/null
    cp -f "$WAV" "$D/debug-last.wav" 2>/dev/null   # for inspecting a bad transcript later
    rm -f "$RAW" "$CHUNK"
    return 0
}

transcribe() {
    "$BIN" -m "$MODEL" -f "$WAV" -nt -otxt -of "$D/out" -l en -t ${CLAUDE_VOICE_THREADS:-24} --prompt "$STT_PROMPT" >/dev/null 2>&1
    tr '\n' ' ' < "$D/out.txt" 2>/dev/null | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' | fix_text
}

run() {
    ensure_ec
    echo $$ > "$PIDF"
    trap 'rm -f "$PIDF" "$WAV" "$D/live.raw" "$D/chunk.raw"; exit 0' INT TERM
    while [ -f "$HOME/.claude/voice-on" ]; do
        capture || continue
        rm -f "$D/barge"   # speech ended: drop the interrupted state immediately
        [ "$CAP_SAMPLES" -lt 3 ] && { reject_capture; rm -f "$WAV"; continue; }   # blip: resume the reply
        DUR=$(soxi -D "$WAV" 2>/dev/null || echo 0)
        awk -v d="$DUR" 'BEGIN{exit !(d<0.35)}' && { reject_capture; rm -f "$WAV"; continue; }
        printf 'thinking\n' > "$STATE"
        TXT=$(transcribe)
        rm -f "$WAV" "$D/out.txt"
        case "$TXT" in ""|"["*"]"|"("*")") echo "$(date +%T.%3N) reject reason=nonspeech" >> "$LOG"; reject_capture; continue ;; esac
        BARGE=0; { [ "${CAP_PAUSED:-0}" -eq 1 ] || [ "${CAP_BARGE:-0}" -eq 1 ]; } && BARGE=1
        if [ "$BARGE" -eq 0 ]; then
            printf '%s' "$TXT" | grep -Eqi '^(you|thank you|thanks|thanks for watching|bye|okay|mm-hmm|um)[.! ]*$' && { echo "$(date +%T.%3N) reject reason=ack text=$TXT" >> "$LOG"; reject_capture; continue; }
        fi
        MINLEN=${CLAUDE_VOICE_MINLEN:-12}
        [ "$BARGE" -eq 1 ] && MINLEN=${CLAUDE_VOICE_MINLEN_BARGE:-2}
        [ ${#TXT} -lt "$MINLEN" ] && { echo "$(date +%T.%3N) reject reason=short text=$TXT" >> "$LOG"; reject_capture; continue; }
        [ -f "$HOME/.claude/voice-speaking" ] && stop_tts   # new input supersedes any reply
        rm -f "$D/barge"
        if [ "$CAP_WORKING" -eq 1 ]; then
            deliver_key Escape   # real interruption: abort the work in progress
            sleep 0.15
        fi
        echo "$(date +%T) live: $TXT" >> "$LOG"
        printf '%s' "$TXT" > "$D/last-text"
        touch "$D/turn-start"
        deliver "$TXT" 1
        # no wait: keep listening while Claude works, so speech can interrupt it
    done
    rm -f "$PIDF" "$WAV"
}

start() {
    [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null && exit 0
    ensure_ec
    [ -f "$D/beep.wav" ] || sox -n -r 44100 -c 1 "$D/beep.wav" synth 0.18 sine 1000 vol 0.9 fade 0.008 0.18 0.05 2>/dev/null
    start_vad
    # load the Higgs TTS model once and keep it warm while live mode is on (no SSD reloads per reply)
    [ -x "$HOME/.claude/voice/higgs-tts.py" ] && setsid "$HOME/.claude/voice/higgs-tts.py" ensure-server >/dev/null 2>&1 &
    # start_eou — Smart Turn model is unusable (scores ~0.97 on silence); disabled to save CPU
    touch "$HOME/.claude/voice-on"
    setsid "$0" run >/dev/null 2>&1 &
    pgrep -f 'voice/widget[.]py$' | xargs -r kill 2>/dev/null
    if ! { [ -f "$WID" ] && kill -0 "$(cat "$WID")" 2>/dev/null; }; then
        # writes its own pid then execs, so WID always names the live process
        setsid sh -c 'echo $$ > "$1"; exec python3 "$2"' _ "$WID" "$WPY" >>"$D/widget.log" 2>&1 &
    fi
    notify-send -t 1500 "🎙 live conversation on" "Talk any time; toggle again to stop" 2>/dev/null
}

stop() {
    [ -f "$PIDF" ] && kill -TERM -- "-$(cat "$PIDF")" 2>/dev/null
    stop_vad
    stop_eou
    [ -f "$WID" ] && kill "$(cat "$WID")" 2>/dev/null
    pgrep -f 'voice/widget[.]py$' | xargs -r kill 2>/dev/null
    rm -f "$PIDF" "$WID" "$STATE" "$D/barge" "$WAV" "$D/live.raw" "$D/chunk.raw" "$HOME/.claude/voice-on" "$HOME/.claude/voice-speaking" "$HOME/.claude/voice-tts.pid"
    pkill -KILL -f claude-voice-tts 2>/dev/null; pkill -KILL -f 'voice/higgs-tts.py speak' 2>/dev/null; pkill -KILL -x paplay 2>/dev/null; pkill -KILL -x piper 2>/dev/null
    pkill -f 'voice/narrator.py run' 2>/dev/null
    pkill -f 'HiggsTTS.cpp/build-cu/bin/higgs_server --model' 2>/dev/null   # free GPU VRAM
    pactl set-sink-mute "$EC_SINK" 0 2>/dev/null
    notify-send -t 1500 "🔇 live conversation off" 2>/dev/null
}

case "${1:-toggle}" in
    start)  start ;;
    stop)   stop ;;
    run)    run ;;
    probe)  capture && soxi -D "$WAV"; rm -f "$WAV" ;;
    *)      if [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null; then stop; else start; fi ;;
esac
