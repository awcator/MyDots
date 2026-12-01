# shellcheck shell=bash
# Backend module for claudeload. Sourced by bin/claudeload.
#
# Two local Strata models, each with its own launcher and port:
#   uncensored -> run-uncensored.sh  (UD-Q4_K_XL, 131k ctx, images, ~40 t/s)  :8090
#   coder      -> run-coder.sh       (IQ1_M, 256 experts, text, ~50 t/s)      :8091
#   inkling    -> PolyStrata run-inkling-*.sh (Inkling-2-Mini UD-Q8_K_XL, 131k ctx, images) :8080
#
#   source claudeload strata            # pick from both
#   source claudeload strata coder      # run the coder model
#   source claudeload strata uncensored # run the uncensored model
#   source claudeload strata inkling    # PolyStrata Inkling (also: claudeload polystrata)
#
# A full model id is still accepted as before (it selects that model from the
# catalog, defaulting to the uncensored launcher).

_cl_backend_run() {
  local arg="${1:-}" model_override="" choice=""
  local repo_dir="${STRATA_REPO:-$_CLD_SIBLINGS/Strata}"

  case "$arg" in
    coder|c|iq1*|*coder*)          choice=coder ;;
    inkling|i|ink*|polystrata|ps)  choice=inkling ;;
    uncensored|u|unc*|*uncensored*) choice=uncensored ;;
    "") ;;
    *) model_override="$arg" ;;                 # a model id: keep the old path
  esac

  if [[ -z "$choice" && -z "$model_override" ]]; then
    choice="$(_cl_pick "Strata model" \
      $'uncensored\tUncensored UD-Q4_K_XL — 131k ctx, images, ~40 t/s\ncoder\tCoder IQ1_M — 256 experts, text, ~50 t/s\ninkling\tPolyStrata Inkling-2-Mini UD-Q8_K_XL — 131k ctx, images, ~36 t/s')" || {
      _cl_warn "  cancelled"; return 1
    }
  fi
  [[ -z "$choice" ]] && choice=uncensored       # a bare model id: default backend

  local launcher default_port
  if [[ "$choice" == inkling ]]; then
    repo_dir="${POLYSTRATA_REPO:-$_CLD_SIBLINGS/PolyStrata}/terminal"
    launcher="$repo_dir/run-inkling-inkling-2-mini-ud-q8_k_xl.sh"
    default_port=8080
  elif [[ "$choice" == coder ]]; then
    launcher="$repo_dir/run-coder.sh"
    default_port=8091
  else
    launcher="$repo_dir/run-uncensored.sh"
    default_port=8090
  fi

  local port
  port="$(_cl_resolve_port "${STRATA_PORT:-}" "$default_port" "$launcher" 's/.*--port[[:space:]]+([0-9]+).*/\1/p')" || return 1
  local base_url="${STRATA_BASE_URL:-http://127.0.0.1:$port}"
  base_url="${base_url%/}"

  _cl_use_endpoint "$base_url" token "${STRATA_AUTH_TOKEN:-test}" || return 1

  if [[ -z "${STRATA_BASE_URL:-}" ]]; then
    if ! _cl_port_up "$port" && [[ ! -f "$launcher" ]]; then
      _cl_die "strata: launcher not found at $launcher (set STRATA_REPO)"
      return 1
    fi
    # a local model loads for 40 s or more; the proxy default (30 s) is too short
    _CL_SPAWN_WAIT="${STRATA_SPAWN_WAIT:-240}" \
      _cl_spawn_proxy "strata-$choice" "$port" \
      bash -c 'cd "$1" && exec "$2" --port "$3"' _ "$repo_dir" "$launcher" "$port" || return 1
  fi

  local models_json
  models_json="$(_cl_fetch_catalog "$base_url/v1/models" "${STRATA_AUTH_TOKEN:-}" 15)" || {
    _cl_die "strata: couldn't fetch models from $base_url"
    return 1
  }

  local tsv
  tsv="$(_cl_basic_models_tsv "$models_json" "" "Strata local model")"

  local base
  if [[ -n "$model_override" ]]; then
    base="$(_cl_select_model "Strata models ($base_url)" "$tsv" "$model_override")" || return 1
  elif [[ -n "$tsv" && "$(printf '%s\n' "$tsv" | grep -c .)" -eq 1 ]]; then
    base="$(printf '%s\n' "$tsv" | head -1 | cut -f1)"        # one model per backend: no second prompt
  else
    base="$(_cl_select_model "Strata models ($base_url)" "$tsv" "")" || return 1
  fi

  _cl_export_models "$base"

  # Claude Code never asks a gateway for the window: an unrecognised model ID
  # is assumed to be 200k.  Declare the engine's real one (both configs use
  # --max-context 131072).
  export CLAUDE_CODE_MAX_CONTEXT_TOKENS="${STRATA_CONTEXT_TOKENS:-131072}"

  _cl_log "Loaded: $ANTHROPIC_MODEL (strata:$choice, $base_url)" \
          "— context: $CLAUDE_CODE_MAX_CONTEXT_TOKENS (declared)"
}
