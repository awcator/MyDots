# shellcheck shell=bash
# Backend module for claudeload. Sourced by bin/claudeload.

# ══════════════════════════════════════════════════════════════════════════════
#  Backend: OpenCode Go  (opencode.ai Go subscription, Anthropic-compatible API)
# ══════════════════════════════════════════════════════════════════════════════
# The Go gateway requires an x-opencode-session header on every request; Claude
# Code sends it via ANTHROPIC_CUSTOM_HEADERS.  Models listed under the OpenAI /
# Responses APIs are still served through the /anthropic/v1/messages endpoint.

_cl_opencodego_py_fmt='
_G="\033[32m"; _Y="\033[33m"; _C="\033[36m"; _R="\033[31m"; _M="\033[35m"
_D="\033[2m"; _B="\033[1m"; _0="\033[0m"
def _c(code, s): return code + str(s) + _0
def _fmt_ctx(n):
    if not n: return "-"
    if n >= 1000000: return ("%.2f" % (n / 1e6)).rstrip("0").rstrip(".") + "M"
    if n >= 1000: return ("%.0f" % (n / 1e3)) + "K"
    return str(n)
def _fmt_p(p):
    p = float(p or 0)
    return "0" if p == 0 else ("%.3f" % p).rstrip("0").rstrip(".")
def _yes(b): return "yes" if b else "no"
def _usage_color(p):
    p = p or 0
    return _G if p < 50 else (_Y if p < 80 else _R)
'

_cl_backend_run() {
  local model_override="${1:-}"

  if [[ -z "${OPENCODE_GO_KEY:-}" ]]; then
    _cl_die "opencodego: OPENCODE_GO_KEY not set (source ~/.otp_secrets)"
    return 1
  fi

  _cl_use_endpoint https://opencode.ai/inference/go/anthropic key "$OPENCODE_GO_KEY" || return 1
  local session
  session="$(uuidgen 2>/dev/null || cat /proc/sys/kernel/random/uuid)"
  export ANTHROPIC_CUSTOM_HEADERS="x-opencode-session: $session"

  local models_json usage_json
  models_json="$(_cl_fetch_json "https://opencode.ai/zen/go/v1/models" "$OPENCODE_GO_KEY")"
  if [[ -z "$models_json" ]]; then
    _cl_die "opencodego: couldn't fetch models from API (is OPENCODE_GO_KEY valid?)"
    return 1
  fi
  usage_json="$(_cl_fetch_json "https://opencode.ai/zen/go/v1/usage" "$OPENCODE_GO_KEY")"

  local tsv
  tsv="$(_cl_models_to_tsv "$models_json" "${_CL_PY_SORT}${_cl_opencodego_py_fmt}"'
import json, os
models = json.loads(os.environ["_CL_JSON"]).get("data", [])
rows = {}
for m in models:
    if not isinstance(m, dict) or not m.get("id"):
        continue
    apis = set((m.get("api") or {}).keys())
    if not apis & {"messages", "chat-completions", "responses"}:
        continue  # embeddings, systemone, image/video models
    mid = m["id"]
    label = m.get("name") or mid
    cost = (m.get("cost") or {}).get("text") or {}
    inp = (cost.get("input") or {}).get("price", 0)
    out = (cost.get("output") or {}).get("price", 0)
    cache_read = ((cost.get("input") or {}).get("cache") or {}).get("read")
    lim = m.get("limit") or {}
    go = ((m.get("go") or {}).get("monthly_usage") or {}).get("go")
    parts = []
    if inp == 0 and out == 0:
        parts.append("🆓 " + _c(_G, "free"))
    else:
        parts.append("💵 " + _c(_G, "in $%s / out $%s" % (_fmt_p(inp), _fmt_p(out))))
        if cache_read is not None:
            parts.append("♻️ " + _c(_C, "cache $%s" % _fmt_p(cache_read)))
    parts.append("📏 " + _c(_C, "ctx %s" % _fmt_ctx(lim.get("context"))))
    if go:
        parts.append("💎 " + _c(_Y, "Go $%s/mo" % _fmt_p(go)))
    if (m.get("go") or {}).get("training"):
        parts.append(_c(_B + _Y, "⚠️ trains on data"))
    if (m.get("go") or {}).get("limited_regions"):
        parts.append(_c(_Y, "⚠️ region-limited"))
    rows[mid] = (mid, label, " · ".join(parts))
for mid, label, status in sorted(rows.values(), key=_nkey):
    print("%s\t%s\t%s" % (mid, label, status))
')"

  local usage_title=""
  if [[ -n "$usage_json" ]]; then
    usage_title="$(_cl_models_to_tsv "$usage_json" '
import json, os
u = json.loads(os.environ["_CL_JSON"]).get("usage", {})
parts = []
for k, label in (("rolling", "5h"), ("weekly", "wk"), ("monthly", "mo")):
    m = u.get(k) or {}
    if m.get("percent") is None:
        continue
    flags = "" if m.get("status", "ok") == "ok" else " (" + m["status"] + ")"
    parts.append("%s %s%%%s" % (label, m["percent"], flags))
print(" · ".join(parts))
')"
  fi

  local base
  base="$(_cl_select_model "OpenCode Go models${usage_title:+ — usage $usage_title}" "$tsv" "$model_override")" \
    || return 1

  # Full cost / limit breakdown for the chosen model.
  local detail
  detail="$(_CL_MODEL="$base" _CL_USAGE="$usage_json" _cl_models_to_tsv "$models_json" "${_cl_opencodego_py_fmt}"'
import json, os
mid = os.environ["_CL_MODEL"]
models = json.loads(os.environ["_CL_JSON"]).get("data", [])
m = next((x for x in models if x.get("id") == mid), {})
if not m:
    raise SystemExit(0)
name = m.get("name") or mid
cost = (m.get("cost") or {}).get("text") or {}
inp = (cost.get("input") or {}).get("price", 0)
out = (cost.get("output") or {}).get("price", 0)
cin = cost.get("input") or {}
cout = cost.get("output") or {}
cred = (cin.get("cache") or {}).get("read")
cwrite = (cin.get("cache") or {}).get("write")
lim = m.get("limit") or {}
go = m.get("go") or {}
mu = go.get("monthly_usage") or {}
mods = (m.get("modalities") or {}).get("input") or []
vision = any(str(x).startswith("image") for x in mods)
print(_c(_B + _M, "── %s · %s ──" % (mid, name)))
if m.get("description"):
    print("  " + _c(_D, m["description"]))
if inp == 0 and out == 0:
    print("  💵 %s : " % _c(_B, "tokens/1M") + _c(_G, "🆓 free"))
else:
    line = "  💵 %s : in %s · cache read %s" % (_c(_B, "tokens/1M"), _c(_G, "$%s" % _fmt_p(inp)), _c(_G, "$%s" % _fmt_p(cred)))
    if cwrite is not None:
        line += " · cache write %s" % _c(_G, "$%s" % _fmt_p(cwrite))
    line += " · out %s" % _c(_Y, "$%s" % _fmt_p(out))
    print(line)
print("  📏 %s : context %s · max output %s · vision %s" % (
    _c(_B, "limits    "), _c(_C, _fmt_ctx(lim.get("context"))),
    _c(_C, _fmt_ctx(lim.get("output"))), _c(_C, _yes(vision))))
# Context-length price overrides (same when-condition on input and output).
ovs = {}
for side, spec in (("in", cin), ("out", cout)):
    for o in spec.get("overrides") or []:
        key = json.dumps(o.get("when"), sort_keys=True)
        d = ovs.setdefault(key, {"when": o.get("when"), "in": None, "out": None, "cache": None})
        d[side] = o.get("price")
        cr = (o.get("cache") or {}).get("read")
        if cr is not None:
            d["cache"] = cr
for d in ovs.values():
    conds = []
    for k, v in (d["when"] or {}).items():
        if isinstance(v, dict):
            for op, val in v.items():
                sym = {"gt": ">", "gte": "≥", "lt": "<", "lte": "≤"}.get(op, op)
                conds.append("%s %s %s" % (k, sym, _fmt_ctx(val) if isinstance(val, (int, float)) and val >= 1000 else val))
        else:
            conds.append("%s = %s" % (k, v))
    p = ["in $%s" % _fmt_p(d["in"]) if d["in"] is not None else None,
         "cache read $%s" % _fmt_p(d["cache"]) if d["cache"] is not None else None,
         "out $%s" % _fmt_p(d["out"]) if d["out"] is not None else None]
    print("  ⚡ %s : %s → %s" % (_c(_B, "overrides "), _c(_Y, ", ".join(conds)), " · ".join(_c(_Y, x) for x in p if x)))
if mu:
    go_v = float(mu.get("go") or 0)
    print("  💎 %s : %s (Go Plus %s · Go Teams %s)" % (
        _c(_B + _Y, "Go plan   "), _c(_B + _Y, "$%s/mo" % _fmt_p(go_v)),
        _c(_Y, "$%s" % _fmt_p(mu.get("go-plus"))), _c(_Y, "$%s" % _fmt_p(mu.get("go-teams")))))
    if go_v:
        print("              " + _c(_Y, "caps on Go: 5h 20%% = $%s · weekly 50%% = $%s" % (
            _fmt_p(go_v * 0.2), _fmt_p(go_v * 0.5))))
elif inp == 0 and out == 0:
    print("  💎 %s : %s" % (_c(_B, "Go plan   "), _c(_G, "🆓 free model (no allowance used)")))
if go:
    print("  🔒 %s : training %s · ZDR %s · limited regions %s" % (
        _c(_B, "privacy   "), _c(_G if not go.get("training") else _Y, _yes(go.get("training"))),
        _c(_G if go.get("zdr") else _D, _yes(go.get("zdr"))),
        _c(_Y if go.get("limited_regions") else _G, _yes(go.get("limited_regions")))))
print("  🚦 %s : %s" % (_c(_B, "surge     "), _c(_G, "✅ none — Go token prices are flat (no peak/off-peak hours)")))
u = json.loads(os.environ.get("_CL_USAGE") or "{}").get("usage", {})
if u:
    ups = []
    for k, label in (("rolling", "5h"), ("weekly", "wk"), ("monthly", "mo")):
        x = u.get(k) or {}
        if x.get("percent") is None:
            continue
        col = _usage_color(x.get("percent")) if x.get("status", "ok") == "ok" else _R
        s = _c(col, "%s %s%%" % (label, x["percent"]))
        if x.get("status") and x["status"] != "ok":
            s += " " + _c(_R, "⚠️ " + x["status"])
        if x.get("resetsAt"):
            s += _c(_D, " (resets %sZ)" % x["resetsAt"][:16].replace("T", " "))
        ups.append(s)
    if ups:
        print("  ⏱️ %s : " % _c(_B, "usage     ") + " · ".join(ups))
')"
  [[ -n "$detail" ]] && _cl_log "$detail"

  local all vendor fast sonnet
  all="$(printf '%s\n' "$tsv" | cut -f1)"
  vendor="$(_cl_vendor_of "$base")"
  fast="$(_cl_derive_fast "$all" "^${vendor}.*(flash|fast|lite|mini|haiku)")"
  printf '%s\n' "$all" | \grep -qxF 'claude-haiku-5-5' && fast='claude-haiku-5-5'
  sonnet="$(_cl_derive_fast "$all" "^${vendor}.*(sonnet|pro|max)" "fast|flash|lite|mini|haiku")"
  : "${fast:=$base}" "${sonnet:=$base}"

  _cl_export_models "$base" "$fast" "$sonnet"
  _cl_log "Loaded: $ANTHROPIC_MODEL (opencodego, https://opencode.ai/inference/go/anthropic)" \
          "— sonnet: $ANTHROPIC_DEFAULT_SONNET_MODEL," \
          "haiku/subagent: $ANTHROPIC_SMALL_FAST_MODEL"
}
