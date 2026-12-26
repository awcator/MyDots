# shellcheck shell=bash
# Backend module for claudeload. Sourced by bin/claudeload.

# ══════════════════════════════════════════════════════════════════════════════
#  Backend: DeepSeek  (api.deepseek.com, direct API)
# ══════════════════════════════════════════════════════════════════════════════
# Token prices and peak-hour windows are parsed live from DeepSeek's pricing
# docs; peak/off-peak state is computed from the current UTC clock.

_cl_deepseek_py='
import json, os, re
from datetime import datetime, timezone, timedelta
_G="\033[32m"; _Y="\033[33m"; _C="\033[36m"; _R="\033[31m"; _M="\033[35m"
_D="\033[2m"; _B="\033[1m"; _0="\033[0m"
def _c(code, s): return code + str(s) + _0

def _ds_parse(md):
    prices, models, windows, weekdays = {}, [], [], False
    for line in (md or "").splitlines():
        if "Peak hours are" in line:
            for a, b in re.findall(r"(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})", line):
                ah, am = map(int, a.split(":")); bh, bm = map(int, b.split(":"))
                windows.append((ah * 60 + am, bh * 60 + bm))
            weekdays = "Monday through Friday" in line
        if not line.startswith("|"): continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells and cells[0] == "MODEL":
            models = [re.sub(r"\(\d+\)$", "", c).strip() for c in cells[3:] if c.strip()]
            for m in models: prices[m] = {}
        elif len(cells) > 3 and cells[0].startswith("PRICING"):
            desc, tier = cells[1].upper(), cells[2].upper()
            if tier not in ("OFF-PEAK", "PEAK"): continue
            if "CACHE HIT" in desc: key = "hit"
            elif "CACHE MISS" in desc: key = "miss"
            elif "OUTPUT" in desc: key = "out"
            else: continue
            for m, v in zip(models, cells[3:]):
                mm = re.search(r"[\d.]+", v)
                if mm: prices[m].setdefault(key, {})[tier] = float(mm.group())
    return prices, windows, weekdays

def _ds_peak_at(dt, windows, weekdays):
    if weekdays and dt.weekday() >= 5: return False
    m = dt.hour * 60 + dt.minute
    return any(a <= m < b for a, b in windows)

def _ds_rate(windows, weekdays):
    now = datetime.now(timezone.utc)
    base = now.replace(second=0, microsecond=0)
    cur = _ds_peak_at(now, windows, weekdays)
    change = None
    for i in range(1, 8 * 1440 + 1):
        dt = base + timedelta(minutes=i)
        if _ds_peak_at(dt, windows, weekdays) != cur:
            change = dt
            break
    return cur, change, now

def _ds_hm(mins):
    h, m = divmod(int(mins), 60)
    return ("%dh %dm" % (h, m)) if h else ("%dm" % m)

def _ds_ist(dt):
    return dt + timedelta(hours=5, minutes=30)

def _ds_rate_line(windows, weekdays):
    cur, change, now = _ds_rate(windows, weekdays)
    mins = None
    if change:
        mins = int((change - now).total_seconds() // 60) + 1
    if cur:
        s = _c(_B + _R, "💀 PEAK 2x NOW")
        if change:
            s += _c(_R, " — ends %s IST in %s" % (
                _ds_ist(change).strftime("%H:%M"), _ds_hm(mins)))
    else:
        s = _c(_B + _G, "✅ OFF-PEAK 1x")
        if change:
            s += _c(_B + _G, " — peak 2x starts %s IST in %s" % (
                _ds_ist(change).strftime("%H:%M"), _ds_hm(mins)))
    return cur, s

def _ds_windows_str(windows):
    return ", ".join("%02d:%02d–%02d:%02d" % (
        ((a + 330) % 1440) // 60, ((a + 330) % 1440) % 60,
        ((b + 330) % 1440) // 60, ((b + 330) % 1440) % 60)
        for a, b in windows) + " IST"

def _ds_windows_utc(windows):
    return ", ".join("%02d:%02d–%02d:%02d UTC" % (a // 60, a % 60, b // 60, b % 60)
                     for a, b in windows)

def _ds_fmt_p(p):
    if p is None: return "-"
    return ("%.3f" % p).rstrip("0").rstrip(".")

def _ds_fmt_ctx(n):
    if not n: return "-"
    if n >= 1000000: return ("%.2f" % (n / 1e6)).rstrip("0").rstrip(".") + "M"
    if n >= 1000: return ("%.0f" % (n / 1e3)) + "K"
    return str(n)
'

_cl_backend_run() {
  local model_override="${1:-}"

  _cl_use_endpoint https://api.deepseek.com/anthropic key "${DEEPSEEK_KEY:-}" || return 1

  local models_json pricing_md
  models_json="$(_cl_fetch_json "https://api.deepseek.com/models" "$ANTHROPIC_API_KEY")"
  if [[ -z "$models_json" ]]; then
    _cl_die "deepseek: couldn't fetch models from API (is DEEPSEEK_KEY set?)"
    return 1
  fi
  pricing_md="$(curl -sfL --max-time 10 "https://api-docs.deepseek.com/quick_start/pricing.md" 2>/dev/null)"

  local ds_py
  ds_py() { _DS_SEL="${_DS_SEL:-}" _DS_MD="$pricing_md" _DS_MODELS="$models_json" \
    python3 -c "${_CL_PY_SORT}"$'\n'"${_cl_deepseek_py}"$'\n'"$1"; }

  # Current rate state from the live clock vs the documented peak windows.
  local state rate_line wins_str
  IFS=$'\t' read -r state rate_line wins_str < <(ds_py '
prices, wins, wk = _ds_parse(os.environ.get("_DS_MD", ""))
cur, line = _ds_rate_line(wins, wk)
w = (_ds_windows_str(wins) + (", Mon-Fri" if wk else "")) if wins else ""
print("%s\t%s\t%s" % ("peak" if cur else "off", line, w))
')
  if [[ -z "$pricing_md" ]]; then
    state=""
    rate_line="rate info unavailable (docs fetch failed)"
  fi

  local warn=""
  if [[ "$state" == peak ]]; then
    warn=$'\033[1;31m💀 PEAK RATES 2× — '"$rate_line"$'\033[0m'
  fi

  local tsv
  tsv="$(ds_py '
prices, wins, wk = _ds_parse(os.environ.get("_DS_MD", ""))
models = json.loads(os.environ.get("_DS_MODELS", "{}")).get("data", [])
_is_peak, _, _ = _ds_rate(wins, wk) if wins else (False, None, None)
state_tag = (_c(_B + _R, "💀 CURRENTLY PEAK") if _is_peak
             else _c(_B + _G, "😊 CURRENTLY OFF-PEAK"))
rows = []
for m in models:
    mid = m.get("id", "")
    desc = "DeepSeek Reasoning Model" if "pro" in mid or "reasoner" in mid else "DeepSeek Standard Model"
    p = prices.get(mid, {})
    off_in = (p.get("miss") or {}).get("OFF-PEAK")
    pk_in = (p.get("miss") or {}).get("PEAK")
    off_out = (p.get("out") or {}).get("OFF-PEAK")
    pk_out = (p.get("out") or {}).get("PEAK")
    parts = []
    if off_in is not None:
        s = "💵 off-peak: in " + _c(_G, "$%s" % _ds_fmt_p(off_in)) + " · out " + _c(_G, "$%s" % _ds_fmt_p(off_out))
        if pk_in is not None and pk_in != off_in:
            s += "  |  peak: in " + _c(_R, "$%s" % _ds_fmt_p(pk_in)) + " · out " + _c(_R, "$%s" % _ds_fmt_p(pk_out))
        parts.append(s)
    if m.get("context_window"): parts.append("📏 " + _c(_C, "ctx %s" % _ds_fmt_ctx(m["context_window"])))
    if m.get("max_output_tokens"): parts.append("📤 " + _c(_C, "max out %s" % _ds_fmt_ctx(m["max_output_tokens"])))
    if wins: parts.append("· " + state_tag)
    rows.append((mid, desc, " · ".join(parts)))
rows.sort(key=_nkey)
for mid, desc, status in rows:
    print("%s\t%s\t%s" % (mid, desc, status))
')"

  local base
  base="$(_cl_select_model "DeepSeek — $rate_line${wins_str:+ · peak hrs $wins_str}" "$tsv" "$model_override")" \
    || return 1

  [[ -n "$warn" ]] && _cl_warn "$warn"$'\033[1;31m  PEAK BILLING ACTIVE — 2× price until off-peak\033[0m'

  # Full cost / limit breakdown for the chosen model.
  local detail
  detail="$(_DS_SEL="$base" ds_py '
mid = os.environ["_DS_SEL"]
prices, wins, wk = _ds_parse(os.environ.get("_DS_MD", ""))
models = json.loads(os.environ.get("_DS_MODELS", "{}")).get("data", [])
m = next((x for x in models if x.get("id") == mid), {})
p = prices.get(mid, {})
print(_c(_B + _M, "── %s · %s ──" % (mid, m.get("name") or mid)))
for tier, label, emoji, col in (("OFF-PEAK", "off-peak 1x", "✅", _G), ("PEAK", "peak 2x", "💀", _R)):
    hit = (p.get("hit") or {}).get(tier)
    miss = (p.get("miss") or {}).get(tier)
    out = (p.get("out") or {}).get(tier)
    if miss is None and out is None: continue
    line = "  %s %s : in %s" % (emoji, _c(_B + col, "%-11s" % label), _c(col, "$%s" % _ds_fmt_p(miss)))
    if hit is not None: line += " · cache hit %s" % _c(col, "$%s" % _ds_fmt_p(hit))
    line += " · out %s" % _c(col, "$%s" % _ds_fmt_p(out))
    print(line)
mods = m.get("input_modalities") or []
vision = any(str(x) == "image" for x in mods)
print("  📏 %s : context %s · max output %s · vision %s" % (
    _c(_B, "limits    "), _c(_C, _ds_fmt_ctx(m.get("context_window"))),
    _c(_C, _ds_fmt_ctx(m.get("max_output_tokens"))), _c(_C, "yes" if vision else "no")))
cur, line = _ds_rate_line(wins, wk)
print("  ⏰ %s : %s" % (_c(_B, "rate now  "), line))
if wins:
    print("  ⚡ %s : %s" % (_c(_B, "surge hrs "),
        _c(_R, "%s%s" % (_ds_windows_str(wins), ", Mon-Fri" if wk else "")) +
        " " + _c(_D, "(%s%s · off-peak = all other hours, incl. weekends & CN holidays)" % (
            _ds_windows_utc(wins), ", Mon-Fri" if wk else ""))))
else:
    print("  ⚡ %s : %s" % (_c(_B, "surge hrs "), _c(_R, "unavailable (pricing docs fetch failed)")))
')"
  [[ -n "$detail" ]] && _cl_log "$detail"

  local fast
  fast="$(echo "$tsv" | cut -f1 | \grep -i flash | head -1)"
  : "${fast:=$base}"

  _cl_export_models "$base" "$fast"

  # Show remaining API balance
  local bal
  bal="$(_cl_fetch_json "https://api.deepseek.com/user/balance" "$ANTHROPIC_API_KEY" \
    | \grep -o '"total_balance":"[^"]*"' | cut -d'"' -f4)"
  [[ -n "$bal" ]] && _cl_log "Balance: \$$bal (deepseek)"
  _cl_log "Loaded: $ANTHROPIC_MODEL (api.deepseek.com)" \
          "— fast/subagent: $CLAUDE_CODE_SUBAGENT_MODEL"
}
