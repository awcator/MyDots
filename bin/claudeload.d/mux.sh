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
  tsv="$(_cl_basic_models_tsv "$models_json" owned_by "")"
  base="$(_cl_select_model "ClaudeMux models ($base_url)" "$tsv" "$model_override")" || return 1

  _cl_export_models "$base"
  _cl_log "Loaded: $ANTHROPIC_MODEL (mux, $base_url)"
}
