# shellcheck shell=bash
# Backend module for claudeload. Sourced by bin/claudeload.
# browser-chat-api — last-resort Anthropic-compatible gateway that drives the
# user's running Brave tabs (claude.ai / chatgpt.com / gemini.google.com) over CDP.
#
#   source claudeload lastresort            # pick claude-web / chatgpt-web / gemini-web
#   source claudeload lastresort claude-web
#
# Env: LASTRESORT_DIR (dir holding server.mjs), LASTRESORT_PORT (8799),
# LASTRESORT_BASE_URL, CDP_URL (Brave debug port, default http://127.0.0.1:9222).

_cl_backend_run() {
  local model_override="${1:-}"
  local dir="${LASTRESORT_DIR:-$_CLD_SIBLINGS/browser-chat-api}"
  local port
  port="$(_cl_resolve_port "${LASTRESORT_PORT:-}" 8799)" || return 1
  local base_url="${LASTRESORT_BASE_URL:-http://127.0.0.1:$port}"
  base_url="${base_url%/}"

  _cl_use_endpoint "$base_url" token "${LASTRESORT_AUTH_TOKEN:-x}" || return 1

  if [[ -z "${LASTRESORT_BASE_URL:-}" ]] && ! _cl_port_up "$port"; then
    _cl_require_node "lastresort" || return 1
    local server="$dir/src/server.mjs"
    [[ -f "$server" ]] || { _cl_die "lastresort: server not found at $server (set LASTRESORT_DIR)"; return 1; }
    _CL_SPAWN_WAIT="${LASTRESORT_SPAWN_WAIT:-30}" \
      _cl_spawn_proxy lastresort "$port" \
      env CDP_URL="${CDP_URL:-http://127.0.0.1:9222}" \
      LASTRESORT_SYSTEM="${LASTRESORT_SYSTEM:-}" \
      node "$server" || return 1
  fi

  # Models are exposed by the gateway's /v1/models, so new providers show up
  # automatically (no hardcoded list here).
  local models_json tsv base
  models_json="$(_cl_fetch_catalog "$base_url/v1/models" "" 5)" || {
    _cl_die "lastresort: couldn't fetch models from $base_url"
    return 1
  }
  # Models come from /v1/models. Loginless providers are listed first with a
  # green ✅ marker. Format: id <TAB> label <TAB> status.
  tsv="$(_CL_FALLBACK_LABEL="browser model" _cl_models_to_tsv "$models_json" "$_CL_PY_SORT"'
import json, os
GREEN = "\033[32m"
RESET = "\033[0m"
payload = json.loads(os.environ["_CL_JSON"])
models = payload.get("data", []) if isinstance(payload, dict) else payload
fallback = os.environ.get("_CL_FALLBACK_LABEL", "browser model")
rows = []
for m in models:
    if not isinstance(m, dict) or not m.get("id"):
        continue
    mid = m["id"]
    ll = bool(m.get("loginless"))
    status = GREEN + "✅ loginless" + RESET if ll else ""
    rows.append((0 if ll else 1, _nkey((mid,)), mid, m.get("label") or fallback, status))
for _, _, mid, label, status in sorted(rows):
    print("%s\t%s\t%s" % (mid, label, status))
')"
  base="$(_cl_select_model "Browser chat models ($base_url)" "$tsv" "$model_override")" || return 1

  _cl_export_models "$base"
  _cl_log "Loaded: $ANTHROPIC_MODEL (lastresort, $base_url)"
}
