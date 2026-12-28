# Shared input delivery: send to the Claude Code pane you are actually looking at
# (focused X window -> tmux client inside it -> its visible pane), then fall back to
# the most recently used tmux client, then the focused X window via xdotool.

_VD_SOCK=""    # tmux socket resolved by tmux_target (same shell only)
_VD_TARGET=""  # target pane resolved by tmux_target

_is_descendant() {   # $1 pid, $2 ancestor pid
    local p=$1 anc=$2 line rest n=0
    while [ -n "$p" ] && [ "$p" -gt 1 ] && [ $n -lt 32 ]; do
        [ "$p" = "$anc" ] && return 0
        { read -r line < "/proc/$p/stat"; } 2>/dev/null || return 1
        rest=${line##*) }
        set -- $rest
        p=$2; n=$((n + 1))
    done
    return 1
}

tmux_target() {
    [ -n "${CLAUDE_VOICE_TMUX_OFF:-}" ] && return 1
    if [ -n "${CLAUDE_VOICE_TMUX:-}" ]; then
        _VD_TARGET=$CLAUDE_VOICE_TMUX; _VD_SOCK=""; echo "$_VD_TARGET"; return 0
    fi
    command -v tmux >/dev/null 2>&1 || return 1

    local sock="" s cpid tty act wpid pri clients pane
    for s in "${TMUX:+${TMUX%%,*}}" "/tmp/tmux-$(id -u)/default" "${TMUX_TMPDIR:+$TMUX_TMPDIR/tmux-$(id -u)/default}"; do
        [ -n "$s" ] && [ -S "$s" ] && { sock=$s; break; }
    done
    [ -n "$sock" ] || return 1
    _tm() { tmux -S "$sock" "$@"; }

    # A client's visible pane if it runs claude, else a claude pane in the same window.
    _pane_of_client() {
        local t=$1 p c
        p=$(_tm display-message -p -c "$t" '#{pane_id}' 2>/dev/null)
        [ -n "$p" ] || return 1
        c=$(_tm display-message -p -t "$p" '#{pane_current_command}' 2>/dev/null)
        if [ "$c" = claude ]; then echo "$p"; return 0; fi
        p=$(_tm list-panes -t "$p" -F '#{pane_id} #{pane_current_command}' 2>/dev/null | awk '$2=="claude"{print $1; exit}')
        [ -n "$p" ] && { echo "$p"; return 0; }
        return 1
    }

    wpid=$(xdotool getwindowfocus getwindowpid 2>/dev/null)

    # Clients ordered: the one inside the focused X window first, then most recently active.
    clients=$(
        while read -r cpid tty act; do
            [ -n "$cpid" ] || continue
            pri=$act
            [ -n "$wpid" ] && _is_descendant "$cpid" "$wpid" && pri=9999999999999
            printf '%s %s\n' "$pri" "$tty"
        done < <(_tm list-clients -F '#{client_pid} #{client_tty} #{client_activity}' 2>/dev/null) | sort -rn
    )

    while read -r pri tty; do
        [ -n "$tty" ] || continue
        if pane=$(_pane_of_client "$tty"); then
            _VD_SOCK=$sock; _VD_TARGET=$pane; echo "$pane"; return 0
        fi
    done <<< "$clients"

    # No attached client with claude: any active claude pane.
    pane=$(_tm list-panes -a -F '#{pane_id} #{pane_current_command} #{pane_active}' 2>/dev/null | awk '$2=="claude" && $3=="1"{print $1; exit}')
    [ -n "$pane" ] && { _VD_SOCK=$sock; _VD_TARGET=$pane; echo "$pane"; return 0; }
    return 1
}

deliver() {   # deliver "text" [enter]
    tmux_target >/dev/null          # sets _VD_TARGET and _VD_SOCK in this shell
    local t=$_VD_TARGET
    if [ -n "$t" ]; then
        if [ -n "$_VD_SOCK" ]; then
            tmux -S "$_VD_SOCK" send-keys -t "$t" -l -- "$1"
            [ "${2:-0}" -eq 1 ] && tmux -S "$_VD_SOCK" send-keys -t "$t" Enter
        else
            tmux send-keys -t "$t" -l -- "$1"
            [ "${2:-0}" -eq 1 ] && tmux send-keys -t "$t" Enter
        fi
    else
        xdotool type --clearmodifiers --delay 0 "$1"
        [ "${2:-0}" -eq 1 ] && xdotool key --clearmodifiers Return
    fi
}

deliver_key() {
    tmux_target >/dev/null
    local t=$_VD_TARGET
    if [ -n "$t" ]; then
        if [ -n "$_VD_SOCK" ]; then tmux -S "$_VD_SOCK" send-keys -t "$t" "$1"
        else tmux send-keys -t "$t" "$1"; fi
    else
        xdotool key --clearmodifiers "$1"
    fi
}

# Prints 1 if the visible Claude pane's status bar shows "esc to interrupt" (busy),
# 0 if it is idle, nothing if tmux/claude pane can't be resolved.
tmux_pane_working() {
    tmux_target >/dev/null || return 0
    local t=$_VD_TARGET out
    [ -n "$t" ] || return 0
    if [ -n "$_VD_SOCK" ]; then
        out=$(tmux -S "$_VD_SOCK" capture-pane -p -t "$t" 2>/dev/null | tail -4)
    else
        out=$(tmux capture-pane -p -t "$t" 2>/dev/null | tail -4)
    fi
    [ -n "$out" ] || return 0
    if printf '%s' "$out" | grep -q 'esc to interrupt'; then echo 1; else echo 0; fi
}
