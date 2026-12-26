# shellcheck shell=bash
# Backend module for claudeload. Sourced by bin/claudeload.
# Multi-provider mux proxy routing <provider>/<model> across claudeload backends.

_cl_backend_run() {
  local model_override="${1:-}"
  local port
  port="$(_cl_resolve_port "${CLAUDEMUX_PORT:-}" 8787)" || return 1
  local base_url="${CLAUDEMUX_BASE_URL:-http://127.0.0.1:$port}"
  base_url="${base_url%/}"

  _cl_use_endpoint "$base_url" token dummy || return 1

  if [[ -z "${CLAUDEMUX_BASE_URL:-}" ]] && ! _cl_port_up "$port"; then
    _cl_require_node "mux" || return 1
    _cl_spawn_proxy claudemux "$port" \
      env DEEPSEEK_KEY="${DEEPSEEK_KEY:-}" OMNIROUTE_KEY="${OMNIROUTE_KEY:-}" \
          OPENCODE_GO_KEY="${OPENCODE_GO_KEY:-}" \
      node "$_CLD_ROOT/bin/claudemux.mjs" "$port" || return 1
  fi

  local models_json tsv base
  models_json="$(_cl_fetch_catalog "$base_url/v1/models" "" 5)" || {
    _cl_die "mux: couldn't fetch models from $base_url (no backends up?)"
    return 1
  }
  tsv="$(_cl_models_to_tsv "$models_json" "${_CL_PY_SORT}"'
import json, os
def _fmt_p(p):
    return ("%.6f" % float(p or 0)).rstrip("0").rstrip(".")
models = json.loads(os.environ["_CL_JSON"]).get("data", [])
rows = {}
for m in models:
    if not isinstance(m, dict) or not m.get("id"):
        continue
    mid = m["id"]
    label = m.get("owned_by") or ""
    cost = (m.get("cost") or {}).get("text") or {}
    inp = (cost.get("input") or {}).get("price")
    out = (cost.get("output") or {}).get("price")
    cache = ((cost.get("input") or {}).get("cache") or {}).get("read")
    status = ""
    if inp is not None and out is not None:
        if inp == 0 and out == 0:
            status = "🆓 free"
        else:
            status = "💵 in $%s · out $%s" % (_fmt_p(inp), _fmt_p(out))
            if cache is not None:
                status += " · ♻️ cache $%s" % _fmt_p(cache)
    rows[mid] = (mid, label, status)
for mid, label, status in sorted(rows.values(), key=_nkey):
    print("%s\t%s\t%s" % (mid, label, status))
')"
  base="$(_cl_select_model "ClaudeMux models ($base_url)" "$tsv" "$model_override")" || return 1

  _cl_export_models "$base"
  _cl_log "Loaded: $ANTHROPIC_MODEL (mux, $base_url)"
}
