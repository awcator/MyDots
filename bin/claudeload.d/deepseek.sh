# shellcheck shell=bash
# Backend module for claudeload. Sourced by bin/claudeload.

# ══════════════════════════════════════════════════════════════════════════════
#  Backend: DeepSeek  (api.deepseek.com, direct API)
# ══════════════════════════════════════════════════════════════════════════════

_cl_backend_run() {
  local model_override="${1:-}"

  _cl_use_endpoint https://api.deepseek.com/anthropic key "${DEEPSEEK_KEY:-}" || return 1

  local models_json
  models_json="$(_cl_fetch_json "https://api.deepseek.com/models" "$ANTHROPIC_API_KEY")"

  if [[ -z "$models_json" ]]; then
    _cl_die "deepseek: couldn't fetch models from API (is DEEPSEEK_KEY set?)"
    return 1
  fi

  # Peak billing: 01:00–04:00 and 06:00–10:00 UTC Mon–Fri (= 06:30–09:30 and
  # 11:30–15:30 IST). Off-peak otherwise incl. weekends/holidays (holidays not tracked).
  local _now=$(( 10#$(date -u +%H%M) )) _dow=$(( 10#$(date -u +%u) ))
  local warn=""
  if (( _dow <= 5 )) && { (( _now >= 100 && _now < 400 )) || (( _now >= 600 && _now < 1000 )); }; then
    warn=$'\033[1;31m💀 PEAK RATES 2× — IST 6:30–9:30 AM, 11:30 AM–3:30 PM\033[0m'
  fi

  local tsv
  tsv="$(_CL_WARN="$warn" _cl_models_to_tsv "$models_json" "${_CL_PY_SORT}"'
import json, os
models = json.loads(os.environ["_CL_JSON"])
rows = []
for m in models.get("data", []):
    mid = m.get("id", "")
    desc = "DeepSeek Reasoning Model" if "pro" in mid or "reasoner" in mid else "DeepSeek Standard Model"
    rows.append((mid, desc, os.environ["_CL_WARN"]))
rows.sort(key=_nkey)
for mid, desc, status in rows:
    print("%s\t%s\t%s" % (mid, desc, status))
')"

  local base
  base="$(_cl_select_model "DeepSeek models (api.deepseek.com)" "$tsv" "$model_override")" \
    || return 1

  [[ -n "$warn" ]] && _cl_warn "$warn"$'\033[1;31m  PEAK BILLING ACTIVE — 2× price until off-peak (IST peak: 6:30–9:30 AM, 11:30 AM–3:30 PM)\033[0m'

  local fast
  fast="$(echo "$tsv" | cut -f1 | \grep -i flash | head -1)"
  : "${fast:=$base}"

  _cl_export_models "$base" "$fast"
  export CLAUDE_CODE_EFFORT_LEVEL=low

  # Show remaining API balance
  local bal
  bal="$(_cl_fetch_json "https://api.deepseek.com/user/balance" "$ANTHROPIC_API_KEY" \
    | \grep -o '"total_balance":"[^"]*"' | cut -d'"' -f4)"
  [[ -n "$bal" ]] && _cl_log "Balance: \$$bal (deepseek)"
  _cl_log "Loaded: $ANTHROPIC_MODEL (api.deepseek.com)" \
          "— fast/subagent: $CLAUDE_CODE_SUBAGENT_MODEL"
}
