#!/usr/bin/env bash
# ╔══════════════════════════════════════════════════════════════════╗
# ║  Claude Code — Beautiful Status Line                            ║
# ║  Nerd Font icons • ANSI TrueColor • Git integration • Caching  ║
# ╚══════════════════════════════════════════════════════════════════╝
set -euo pipefail

# ── Read JSON from stdin ──────────────────────────────────────────
INPUT=$(cat)

# ── Parse fields via jq ──────────────────────────────────────────
eval "$(printf '%s' "$INPUT" | jq -r '
  @sh "MODEL=\(.model.display_name // "Unknown")",
  @sh "MODEL_ID=\(.model.id // "")",
  @sh "CWD=\(.workspace.current_dir // .cwd // "")",
  @sh "CTX_USED=\(.context_window.used_percentage // 0)",
  @sh "CTX_SIZE=\(.context_window.context_window_size // 0)",
  @sh "CTX_TOTAL_IN=\(.context_window.total_input_tokens // 0)",
  @sh "COST=\(.cost.total_cost_usd // 0)",
  @sh "DURATION=\(.cost.total_duration_ms // 0)",
  @sh "LINES_ADDED=\(.cost.total_lines_added // 0)",
  @sh "LINES_REMOVED=\(.cost.total_lines_removed // 0)",
  @sh "VIM_MODE=\(.vim.mode // "")",
  @sh "WORKTREE=\(.worktree.name // .workspace.git_worktree // "")",
  @sh "VERSION=\(.version // "")",
  @sh "SESSION_ID=\(.session_id // "")",
  @sh "TRANSCRIPT=\(.transcript_path // "")",
  @sh "SESSION_TITLE_IN=\(.session_title // .session_name // .name // "")",
  @sh "EFFORT=\(.effort.level // "")",
  @sh "FAST_MODE=\(.fast_mode // false)"
')"

# ── Session title (hook/AI/renamed name from session metadata) ────
SESSION_TITLE="${SESSION_TITLE_IN:-}"
if [ -z "$SESSION_TITLE" ] && [ -n "$SESSION_ID" ]; then
    for sf in "$HOME/.claude/sessions"/*.json; do
        [ -f "$sf" ] || continue
        sid_in_file=$(jq -r '.sessionId // empty' "$sf" 2>/dev/null || true)
        if [ "$sid_in_file" = "$SESSION_ID" ]; then
            SESSION_TITLE=$(jq -r '.name // empty' "$sf" 2>/dev/null || true)
            if [ -n "$SESSION_TITLE" ]; then break; fi
        fi
    done
fi

# ── Colors (TrueColor ANSI) ──────────────────────────────────────
RST='\033[0m'
BOLD='\033[1m'

# Palette — soft pastels that look great on dark terminals
C_PURPLE='\033[38;2;180;130;255m'      # lavender
C_BLUE='\033[38;2;110;180;255m'        # sky blue
C_CYAN='\033[38;2;100;220;220m'        # teal
C_GREEN='\033[38;2;130;220;130m'       # mint
C_YELLOW='\033[38;2;240;210;100m'      # warm gold
C_ORANGE='\033[38;2;255;170;80m'       # peach
C_RED='\033[38;2;255;110;110m'         # coral
C_PINK='\033[38;2;255;140;200m'        # pink
C_GRAY='\033[38;2;120;120;140m'        # muted gray

# ── Nerd Font Icons ───────────────────────────────────────────────
ICON_MODEL="󰧑"        # brain / AI
ICON_FOLDER=""        # folder
ICON_GIT="󰘬"         # git branch
ICON_CLOCK=""        # clock
ICON_DOLLAR="󰄛"       # dollar
ICON_CTX="󰍛"          # memory/context
ICON_VIM=""          # vim
ICON_TREE=""         # tree/worktree
ICON_SEP_THIN="|"    # thin separator
ICON_CRON="⏱"         # cron/timer
ICON_TASK="⚡"         # tok/s
ICON_TITLE=""       # session title tag

# ── Cached Git Info (cache for 10 seconds) ────────────────────────
GIT_CACHE="/tmp/.claude-statusline-git-$(id -u)-${CWD//\//_}"   # stable per user+repo: "$$" made every paint a cache miss
GIT_INFO=""
GIT_DIFF=""
if [ -n "$CWD" ] && [ -d "$CWD" ]; then
    if [ -f "$GIT_CACHE" ] && [ "$(( $(date +%s) - $(stat -c %Y "$GIT_CACHE" 2>/dev/null || echo 0) ))" -lt 10 ]; then
        read -r GIT_INFO < "$GIT_CACHE" || true
        GIT_DIFF=$(sed -n '2p' "$GIT_CACHE" 2>/dev/null || true)
    else
        GIT_BRANCH=$(GIT_OPTIONAL_LOCKS=0 git -C "$CWD" symbolic-ref --short HEAD 2>/dev/null || GIT_OPTIONAL_LOCKS=0 git -C "$CWD" rev-parse --short HEAD 2>/dev/null || echo "")
        if [ -n "$GIT_BRANCH" ]; then
            GIT_DIRTY=$(GIT_OPTIONAL_LOCKS=0 git -C "$CWD" status --porcelain 2>/dev/null | head -1)
            if [ -n "$GIT_DIRTY" ]; then
                GIT_INFO="${GIT_BRANCH} ✱"
            else
                GIT_INFO="${GIT_BRANCH}"
            fi

            # Diff stats (+X -Y)
            GIT_STATS=$(GIT_OPTIONAL_LOCKS=0 git -C "$CWD" diff --shortstat 2>/dev/null || echo "")
            if [ -n "$GIT_STATS" ]; then
                INS=$(echo "$GIT_STATS" | grep -oP '\d+(?=\s*insertion)' || echo 0)
                DEL=$(echo "$GIT_STATS" | grep -oP '\d+(?=\s*deletion)' || echo 0)
                if [ -z "$INS" ] || [ "$INS" = "0" ]; then INS=$(echo "$GIT_STATS" | awk '{for(i=1;i<=NF;i++) if($i~/insertion/) print $(i-1)}' || echo 0); fi
                if [ -z "$DEL" ] || [ "$DEL" = "0" ]; then DEL=$(echo "$GIT_STATS" | awk '{for(i=1;i<=NF;i++) if($i~/deletion/) print $(i-1)}' || echo 0); fi

                [ "${INS:-0}" -gt 0 ] && GIT_DIFF+="${C_GREEN}+${INS}${RST} "
                [ "${DEL:-0}" -gt 0 ] && GIT_DIFF+="${C_RED}-${DEL}${RST} "
                GIT_DIFF=$(echo -e "$GIT_DIFF" | sed 's/ $//')
            fi
        fi
        echo "$GIT_INFO" > "$GIT_CACHE" 2>/dev/null || true
        echo -E "$GIT_DIFF" >> "$GIT_CACHE" 2>/dev/null || true
    fi
fi

# ── Active Crons ─────────────────────────────────────────────────
CRONS_COUNT=0
if [ -n "$CWD" ] && [ -f "$CWD/.claude/scheduled_tasks.json" ]; then
    CRONS=$(cat "$CWD/.claude/scheduled_tasks.json" 2>/dev/null || echo "{}")
    if [ "$CRONS" != "{}" ] && [ "$CRONS" != "[]" ] && [ "$CRONS" != "" ]; then
        CRONS_COUNT=$(echo "$CRONS" | jq '.tasks | length' 2>/dev/null || echo 0)
    fi
fi

# ── Active Subagents (only ones whose meta.json isn't finished) ──
TASKS_COUNT=0
if [ -n "$TRANSCRIPT" ] && [ -n "$SESSION_ID" ]; then
    TASK_DIR="/tmp/claude-$(id -u)/$(basename "$(dirname "$TRANSCRIPT")")/$SESSION_ID/tasks"
    if [ -d "$TASK_DIR" ]; then
        for link in "$TASK_DIR"/*.output; do
            [ -L "$link" ] || continue
            tgt=$(readlink "$link" 2>/dev/null) || continue
            mfile="${tgt%.jsonl}.meta.json"
            if [ ! -f "$mfile" ] || ! grep -Eq '"finished"[[:space:]]*:[[:space:]]*true' "$mfile" 2>/dev/null; then
                TASKS_COUNT=$((TASKS_COUNT + 1))
            fi
        done
    fi
fi

# ── Token speed + backend-accurate cost (incremental transcript scan) ──
CALC_COST=0
TOK_SPEED=""
if [ -n "$TRANSCRIPT" ] && [ -f "$TRANSCRIPT" ]; then
    STATS_STATE="/tmp/.claude-statusline-stats-$(id -u)-${SESSION_ID}.json"
    if STATS_OUT=$(python3 -I - "$TRANSCRIPT" "$STATS_STATE" "$SESSION_ID" <<'PY' 2>/dev/null
import sys, os, json, glob, datetime

transcript, state_path, session_id = sys.argv[1:4]
base_url = os.environ.get("ANTHROPIC_BASE_URL", "")
model_env = os.environ.get("ANTHROPIC_MODEL", "")
sig = base_url + "|" + model_env

def rates(model):
    m = (model or "").lower()
    if "deepseek" in base_url.lower() or "deepseek" in m:
        if "pro" in m.split("/")[-1]:
            return ((0.044, 1.32, 3.96), (0.022, 0.66, 1.98))
        return ((0.006, 0.30, 1.20), (0.003, 0.15, 0.60))
    return None

def is_peak(ts):
    return ts.weekday() < 5 and (1 <= ts.hour < 4 or 6 <= ts.hour < 10)

try:
    with open(state_path) as fh:
        state = json.load(fh)
except Exception:
    state = {}
if state.get("sig") != sig:
    state = {"sig": sig, "files": {}, "speed": [], "cost": 0.0}
files = state.setdefault("files", {})
speed_list = state.setdefault("speed", [])

paths = [transcript]
subdir = os.path.join(os.path.dirname(transcript), session_id, "subagents")
paths += sorted(glob.glob(os.path.join(subdir, "*.jsonl")))

for p in paths:
    fs = files.setdefault(p, {"off": 0, "last_id": None, "last_req": None})
    try:
        with open(p, "rb") as fh:
            fh.seek(fs["off"])
            data = fh.read()
    except OSError:
        continue
    cut = data.rfind(b"\n")
    if cut < 0:
        continue
    chunk = data[:cut + 1]
    fs["off"] += len(chunk)
    for raw in chunk.splitlines():
        try:
            o = json.loads(raw)
        except Exception:
            continue
        t = o.get("type")
        if t == "api-request":
            ts = o.get("timestamp")
            if ts:
                fs["last_req"] = ts
        elif t == "assistant":
            m = o.get("message") or {}
            mid = m.get("id")
            if not mid or mid == fs.get("last_id"):
                continue
            fs["last_id"] = mid
            ts = o.get("timestamp")
            if not ts:
                continue
            try:
                dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
            except ValueError:
                continue
            u = m.get("usage") or {}
            out = u.get("output_tokens", 0) or 0
            inp = u.get("input_tokens", 0) or 0
            cr = u.get("cache_read_input_tokens", 0) or 0
            cw = u.get("cache_creation_input_tokens", 0) or 0
            r = rates(m.get("model"))
            if r:
                hit, miss, outp = r[0] if is_peak(dt) else r[1]
                state["cost"] = state.get("cost", 0.0) + (inp * miss + cr * hit + cw * miss + out * outp) / 1e6
            lr = fs.get("last_req")
            if lr and out > 0 and p == transcript:
                try:
                    start = datetime.datetime.fromisoformat(lr.replace("Z", "+00:00"))
                except ValueError:
                    start = None
                if start:
                    d = (dt - start).total_seconds()
                    if 0.1 < d < 900:
                        speed_list.append(min(out / d, 5000.0))
                        del speed_list[:-5]

try:
    with open(state_path, "w") as fh:
        json.dump(state, fh)
except OSError:
    pass

sp = state.get("speed") or []
speed = round(sum(sp[-3:]) / len(sp[-3:])) if sp else ""
print(f"{state.get('cost', 0.0):.6f} {speed}")
PY
    ); then
        read -r CALC_COST TOK_SPEED <<< "$STATS_OUT"
    fi
fi

# ── Context window vs auto-compact window ────────────────────────
COMPACT_WINDOW="$CTX_SIZE"
if [ -n "$MODEL_ID" ] && [ -f "$HOME/.claude/settings.json" ]; then
    ACW=$(jq -r --arg m "$MODEL_ID" '.modelSettings[$m].autoCompactWindow // empty' "$HOME/.claude/settings.json" 2>/dev/null || true)
    if [[ "$ACW" =~ ^[0-9]+$ ]] && [ "$ACW" -gt 0 ]; then COMPACT_WINDOW="$ACW"; fi
fi
if [ "${COMPACT_WINDOW:-0}" -gt 0 ] && [ "${CTX_TOTAL_IN:-0}" -gt 0 ]; then
    CTX_PCT=$(awk -v t="$CTX_TOTAL_IN" -v w="$COMPACT_WINDOW" 'BEGIN{ p=t*100/w; if(p>100)p=100; printf "%d", p+0.5 }')
else
    CTX_PCT=${CTX_USED%.*}
fi
CTX_PCT=${CTX_PCT:-0}

# ── Format duration ──────────────────────────────────────────────
format_duration() {
    local ms=$1
    local secs=$(( ms / 1000 ))
    if [ "$secs" -lt 60 ]; then
        echo "${secs}s"
    elif [ "$secs" -lt 3600 ]; then
        echo "$(( secs / 60 ))m $(( secs % 60 ))s"
    else
        echo "$(( secs / 3600 ))h $(( secs % 3600 / 60 ))m"
    fi
}

# ── Format cost ──────────────────────────────────────────────────
format_cost() {
    local cost=$1
    echo "$cost" | awk '{
        if ($1 < 0.01) printf "%.4f", $1
        else if ($1 < 1) printf "%.3f", $1
        else printf "%.2f", $1
    }'
}

# ── Context Window Bar ────────────────────────────────────────────
make_ctx_bar() {
    local pct=$1
    local bar_width=12
    local filled=$(( pct * bar_width / 100 ))
    local empty=$(( bar_width - filled ))
    local bar=""
    local color

    if [ "$pct" -lt 50 ]; then color="$C_GREEN"
    elif [ "$pct" -lt 75 ]; then color="$C_YELLOW"
    elif [ "$pct" -lt 90 ]; then color="$C_ORANGE"
    else color="$C_RED"
    fi

    bar="${color}"
    for (( i=0; i<filled; i++ )); do bar+="█"; done
    bar+="${C_GRAY}"
    for (( i=0; i<empty; i++ )); do bar+="░"; done
    bar+="${RST}"

    echo -e "${bar} ${color}${pct}%${RST}"
}

# ── Compaction warning ────────────────────────────────────────────
COMPACT_WARN=""
if [ "$CTX_PCT" -ge 75 ]; then
    if [ "$CTX_PCT" -ge 90 ]; then
        COMPACT_WARN=" ${C_RED}${BOLD}⚠ compact ${CTX_PCT}%${RST}"
    else
        COMPACT_WARN=" ${C_ORANGE}⚠ compact ${CTX_PCT}%${RST}"
    fi
fi

# ── Build Line 1: Model + Version + Effort + Project + Git ────────
PROJECT_NAME=""
if [ -n "$CWD" ]; then
    PROJECT_NAME="$CWD"
    if [ -n "$HOME" ] && [[ "$PROJECT_NAME" == "$HOME" || "$PROJECT_NAME" == "$HOME"/* ]]; then
        PROJECT_NAME="~${PROJECT_NAME#"$HOME"}"
    fi
fi

LINE1=""

# Model badge
LINE1+="${C_PURPLE}${BOLD}${ICON_MODEL} ${MODEL}${RST}"

# Version
if [ -n "$VERSION" ]; then
    LINE1+=" ${C_GRAY}v${VERSION}${RST}"
fi

# Effort + fast mode
if [ -n "$EFFORT" ] && [ "$EFFORT" != "null" ]; then
    case "$EFFORT" in
        low)       EFFORT_COLOR="$C_GRAY" ;;
        medium)    EFFORT_COLOR="$C_CYAN" ;;
        high)      EFFORT_COLOR="$C_YELLOW" ;;
        xhigh|max) EFFORT_COLOR="$C_RED" ;;
        *)         EFFORT_COLOR="$C_GRAY" ;;
    esac
    LINE1+=" ${EFFORT_COLOR}effort:${EFFORT}${RST}"
fi
if [ "$FAST_MODE" = "true" ]; then
    LINE1+=" ${C_YELLOW}fast${RST}"
fi

# Separator
LINE1+=" ${C_GRAY}${ICON_SEP_THIN}${RST} "

# Project folder
if [ -n "$PROJECT_NAME" ]; then
    LINE1+="${C_BLUE}${ICON_FOLDER} ${PROJECT_NAME}${RST}"
fi

# Git branch & diff stats
if [ -n "$GIT_INFO" ]; then
    LINE1+=" ${C_GRAY}${ICON_SEP_THIN}${RST} "
    LINE1+="${C_ORANGE}${ICON_GIT} ${GIT_INFO}${RST}"
    if [ -n "$GIT_DIFF" ]; then
        LINE1+=" [${GIT_DIFF}]"
    fi
fi

# Worktree indicator
if [ -n "$WORKTREE" ]; then
    LINE1+=" ${C_PINK}${ICON_TREE} ${WORKTREE}${RST}"
fi

# Vim mode
if [ -n "$VIM_MODE" ] && [ "$VIM_MODE" != "null" ]; then
    LINE1+=" ${C_GRAY}${ICON_SEP_THIN}${RST} "
    case "$VIM_MODE" in
        NORMAL)  LINE1+="${C_BLUE}${BOLD}${ICON_VIM} NOR${RST}" ;;
        INSERT)  LINE1+="${C_GREEN}${BOLD}${ICON_VIM} INS${RST}" ;;
        VISUAL*) LINE1+="${C_PURPLE}${BOLD}${ICON_VIM} VIS${RST}" ;;
        *)       LINE1+="${C_GRAY}${ICON_VIM} ${VIM_MODE}${RST}" ;;
    esac
fi

# ── Build Line 2: Voice + Context + tok/s + Cost + Duration + Tasks ──
LINE2=""

# Voice indicators (PTT recorder / spoken reply)
if [ -f "$HOME/.local/share/claude-voice/loop.pid" ] && kill -0 "$(cat "$HOME/.local/share/claude-voice/loop.pid" 2>/dev/null)" 2>/dev/null; then
    LINE2+="${C_PURPLE}${BOLD}󰍬 LIVE${RST}  "
elif [ -f "$HOME/.local/share/claude-voice/rec.pid" ] && kill -0 "$(cat "$HOME/.local/share/claude-voice/rec.pid" 2>/dev/null)" 2>/dev/null; then
    LINE2+="${C_RED}${BOLD}󰍬 REC${RST}  "
elif [ -f "$HOME/.claude/voice-speaking" ]; then
    LINE2+="${C_CYAN}󰔊 SPEAK${RST}  "
fi

# Context bar + compaction warning
LINE2+="${C_CYAN}${ICON_CTX}${RST} $(make_ctx_bar "$CTX_PCT")${COMPACT_WARN}"

# Separator
LINE2+="  ${C_GRAY}${ICON_SEP_THIN}${RST}  "

# tok/s
if [ -n "$TOK_SPEED" ]; then
    LINE2+="${C_PURPLE}${ICON_TASK} ${TOK_SPEED} tok/s${RST} ${C_GRAY}${ICON_SEP_THIN}${RST} "
fi

# Cost (computed from the backend claudeload selected)
BILL_MODEL="${MODEL_ID:-$MODEL}"
BILL="unknown"
if [[ "${ANTHROPIC_BASE_URL:-}" == *deepseek* || "$BILL_MODEL" == *deepseek* ]]; then
    BILL="deepseek"
elif [[ "$BILL_MODEL" == claude* ]]; then
    BILL="claude"
else
    case "${ANTHROPIC_BASE_URL:-}" in
        http://localhost:8080*|http://127.0.0.1:8080*|http://localhost:8090*|http://127.0.0.1:8090*|http://localhost:8091*|http://127.0.0.1:8091*)
            BILL="free" ;;
    esac
fi
case "$BILL" in
    deepseek) COST_FMT=$(format_cost "$CALC_COST") ;;
    claude)   COST_FMT=$(format_cost "$COST") ;;
    free)     COST_FMT="0.00" ;;
    *)        COST_FMT="n/a" ;;
esac
LINE2+="${C_GREEN}${ICON_DOLLAR} \$${COST_FMT}${RST}"

# Lines changed
if [ "${LINES_ADDED:-0}" -gt 0 ] || [ "${LINES_REMOVED:-0}" -gt 0 ]; then
    LINE2+=" ${C_GREEN}+${LINES_ADDED}${RST} ${C_RED}-${LINES_REMOVED}${RST}"
fi

# Separator
LINE2+=" ${C_GRAY}${ICON_SEP_THIN}${RST} "

# Duration
DUR_FMT=$(format_duration "$DURATION")
LINE2+="${C_YELLOW}${ICON_CLOCK} ${DUR_FMT}${RST}"

# Session title
if [ -n "$SESSION_TITLE" ]; then
    LINE2+=" ${C_GRAY}${ICON_SEP_THIN}${RST} ${C_PINK}${BOLD}${ICON_TITLE} ${SESSION_TITLE}${RST}"
fi

# Crons and active subagents
if [ "$CRONS_COUNT" -gt 0 ] || [ "$TASKS_COUNT" -gt 0 ]; then
    LINE2+=" ${C_GRAY}${ICON_SEP_THIN}${RST} "

    if [ "$CRONS_COUNT" -gt 0 ]; then
        LINE2+="${C_ORANGE}${ICON_CRON} ${CRONS_COUNT}${RST} "
    fi

    if [ "$TASKS_COUNT" -gt 0 ]; then
        LINE2+="${C_BLUE}⚙ ${TASKS_COUNT}${RST}"
    fi
fi

# ── Output ────────────────────────────────────────────────────────
echo -e "$LINE1"
echo -e "$LINE2"
