---
name: explainer-html
description: Build one self-contained, step-by-step animated HTML explainer (sequence diagrams, timelines, flows, charts, state machines) by fanning out parallel subagents that each write JSON slides. Use when the user says "explain this as an html/animated explainer", "make a step-by-step html", "visualize these findings", "explainer page", or "/explainer-html" — for code reviews, bug explainers, design walkthroughs, incidents.
---

# Explainer HTML

Output: one offline `index.html` (vanilla JS, no CDN) built from JSON slides by `~/.claude/skills/explainer-html/build.py` + `template.html`. Same look/controls as the auth-review page: sticky header, jump select, Next ▶ steps through every visual on a slide then moves on, ←/→/Space, Shift+arrows skip a slide, URL hash = slide, Ctrl+P prints all steps revealed. Works on phones: swipe left/right to move between slides, the layout adapts to narrow screens, and wide diagrams scroll sideways. build.py also writes a static copy of every slide into the page, so viewers with JS turned off (such as Android file and WhatsApp previews) still show the content. Keep template JS to ES2019 syntax (no `||=` or `??=`) so older WebViews can run it.

## Procedure

1. **Frame.** Pick a `slug`, a `kind` (`review` | `explainer` | `incident`), and `outdir` (default `~/Documents/explainers/<slug>/`, `mkdir -p` it). Split the topic into **2–4 independent chunks** (by finding group, component, or phase) so each subagent can work alone. If the ask is ambiguous, pick the most useful reading and say so; don't stall.

2. **Fan out.** In ONE message, launch 2–4 `general-purpose` Agent calls in parallel. Each prompt contains:
   - its chunk: scope, the files/dirs to read, and the findings/facts you already have for it;
   - "Read-only on source code. Write ONLY `<outdir>/part-N.json` (a JSON array of slides). No other files, no installs, no network, no browsers.";
   - the **Slide schema** section below, pasted verbatim;
   - the authoring rules: pick the visual that fits (`sequence` = message passing between systems, `timeline` = timing/TTL/expiry/races, `flow` = control/data flow and branches, `chart` = numbers/benchmarks, `state` = lifecycles); 1–2 visuals per slide, 3–8 steps each; labels ≤ 4 words, detail goes in `note`; plain language plus an everyday analogy; mark failure steps `bad:true` and healthy/fixed steps `ok:true`; one topical `emoji` per slide; `callouts` for must-not-miss notes; `table` for option comparisons; a runnable bash `repro_script` (curl/xargs/grep, env-var inputs, `# expect:` comments) wherever the issue can be triggered from a Linux shell; use real `file:line`, small unified diffs, short `current_code` excerpts; ids unique within the chunk, prefixed per chunk (A1, B1…); validate with `python3 -c "import json;json.load(open('<file>'))"` before finishing.

3. **Assemble.** While they run, write `<outdir>/meta.json` yourself. When all are done:
   ```bash
   python3 ~/.claude/skills/explainer-html/build.py <outdir>            # add --sort none for narrative order
   python3 -c "import re,sys;open('/tmp/explainer.js','w').write(re.search(r'<script>(.*)</script>',open(sys.argv[1]).read(),re.S).group(1))" <outdir>/index.html
   node --check /tmp/explainer.js
   ```
   Fix every `WARN:` on stderr (edit the part files directly) and rebuild. Do not use Playwright or headless browsers to verify.

4. **Open + report.** If on a desktop session (`$DISPLAY` or `$WAYLAND_DISPLAY` set), run `xdg-open <outdir>/index.html`; otherwise ask first. Report the path, slide count, and per-severity counts printed by build.py.

## meta.json

```json
{"title": "Auth branch review", "subtitle": "What this is", "emoji": "🔐",
 "intro": "Plain text. Blank line = new paragraph.", "kind": "review", "sort": "severity"}
```
`kind` picks headings: review = What's wrong / Proposed small fix; explainer = What it is / Change; incident = What happened / Fix. `sort`: `severity` (CRITICAL, HIGH, MEDIUM, LOW, INFO) or `none` (file order).

## Slide schema

Every field is optional except `id` and `title`; cards with no data are left out.

```json
{
  "id": "A1", "title": "Short headline",
  "severity": "HIGH|MEDIUM|LOW|INFO", "verdict": "CONFIRMED|PLAUSIBLE", "area": "Portal backend",
  "file": "path/to/file.go:123",
  "plain": "What's wrong / what it is, in plain language.",
  "analogy": "Everyday comparison.",
  "visuals": [ /* one or more visuals, see below */ ],
  "reproduce": ["step 1", "step 2"],
  "impact": "What people will see.",
  "diff": "--- a/f.go\n+++ b/f.go\n@@ -1 +1 @@\n-old\n+new",
  "fix_explained": "Why the fix works.",
  "current_code": "verbatim excerpt",
  "repro_script": [{"title":"Reproduce it yourself (bash)","note":"Run on the node; needs curl.","code":"#!/usr/bin/env bash\nset -euo pipefail\n# ..."}],
  "emoji": "🧊",
  "callouts": [{"kind":"tip|warn|danger|ok","text":"Boxed note with its own emoji; \n keeps line breaks."}],
  "table": {"title":"Options compared","head":["#","Option","Pros","Cons"],"rows":[["1","…","…","…"]]}
}
```

**Look and feel (built in, so don't restyle it):** severity sets the slide header color and badge emoji (🚨 CRITICAL, 🔴 HIGH, 🟠 MEDIUM, 🟢 LOW, 🔵 INFO). Every card type has its own color and emoji heading (🚨/🔎/📘 what, 🔁⏱️🔀📊🔄 visuals, 🧪 reproduce, 💥 impact, 🛠️ fix, 📄 code, 🧾 table). Red ⚠ is `bad:true`. Green ✓ is `ok:true` and works on sequence steps, timeline events, flow nodes/edges and states. Use it for the fixed or healthy path so readers can compare it with the red path.

**Emoji rules:** give every slide one `emoji` that matches its topic (🔐 auth, 🧊 cache, 🏁 race, 🛡️ security, 🧪 test, ⚖️ options, ✅ confirmed). One emoji may also start a visual `title` or a label. Never put more than one emoji in a label, and never write emoji inside `diff`/`current_code`. Use `callouts` for the one or two things a reader must not miss: `danger` = security or data loss, `warn` = a trap or caveat, `tip` = how to check it yourself, `ok` = what's confirmed safe. Use `table` for comparing options or before/after.

**Reproduce with Linux CLI (expected on every bug/incident/review slide that can be triggered):** besides the prose `reproduce` steps, give `repro_script`: one or more copy-pasteable bash scripts (rendered in a 🐧 card with a 📋 copy button). Use only standard tools (`bash`, `curl`, `xargs -P`, `seq`, `grep`, `awk`, `jq`/`openssl` if needed). Start with `#!/usr/bin/env bash` and `set -euo pipefail`, take inputs as env vars at the top with a `# fill me` comment (`: "${AUTH:?set AUTH}"`), never hard-code real secrets, and write `# expect: …` comments that say what output means bug vs no bug (e.g. `sort | uniq -c` of status codes). Prefer read-only/idempotent requests. Mark anything destructive with a `# ⚠️` comment. A string works too, as `"repro_script": "…"`.
Legacy `"animation": {actors, steps}` still works and is drawn as a `sequence` visual before `visuals`.

Every visual can have `"title"`. Step captions come from each item's `note` (or a `notes: [...]` array, one per step, for flow/chart/state) and fall back to the label.

**sequence**: one arrow per step; `from == to` draws a box on that actor.
```json
{"type":"sequence","actors":["Browser","Portal","IdP"],
 "steps":[{"from":"Browser","to":"Portal","label":"POST /login","note":"..."},
          {"from":"Portal","to":"Portal","label":"token expired","bad":true}]}
```
**timeline**: one event per step; `dur` draws a bar, no `dur` draws a dot; markers are dashed vertical lines.
```json
{"type":"timeline","lanes":["Browser","Portal"],"unit":"s",
 "events":[{"lane":"Portal","t":0,"dur":300,"label":"token valid"},{"lane":"Browser","t":305,"label":"late call","bad":true,"note":"..."}],
 "markers":[{"t":300,"label":"token expires"}]}
```
**flow**: left-to-right layers starting from root nodes. An edge id is `"from->to"`, or set `id`. `steps` lists ids to highlight; if omitted, one step per node.
```json
{"type":"flow","nodes":[{"id":"req","label":"Request"},{"id":"mw","label":"Middleware"},{"id":"fail","label":"No session","bad":true}],
 "edges":[{"from":"req","to":"mw"},{"from":"mw","to":"fail","label":"no cookie","bad":true}],
 "steps":[["req"],["mw","req->mw"],["fail","mw->fail"]]}
```
**chart**: one label (category) per step; values above `bad_threshold` are drawn red; values must be ≥ 0.
```json
{"type":"chart","chart":"bar","title":"p95 latency","unit":"ms","bad_threshold":200,
 "labels":["pod-1","pod-2"],"series":[{"name":"p95","values":[120,260]}]}
```
`"chart":"line"` uses the same fields, and you can give several series.

**state**: steps walk `path`. Fewer than 5 states sit in a row, more sit in a ring. A self-transition (`from == to`) draws a loop.
```json
{"type":"state","states":[{"id":"new","label":"New"},{"id":"active","label":"Active"},{"id":"expired","label":"Expired","bad":true}],
 "transitions":[{"from":"new","to":"active","label":"login"},{"from":"active","to":"expired","label":"TTL"}],
 "path":["new","active","expired"]}
```

Working example covering every type: `~/.claude/skills/explainer-html/example/` (`part-1.json`, `meta.json`, built `index.html`).
