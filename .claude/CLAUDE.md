# Git Commits
- Never add "Co-Authored-By" lines to commit messages
- Never commit or push changes unless the user explicitly says to commit/push

# WhatsApp notifications
- A WhatsApp MCP server (name: `whatsapp`) with a `send_message` tool is available.
- ALWAYS send to the user's watch number. The recipient is baked into the `wa` binary (and the `send_message` tool) — do not pass a number, and never use "self"/"me" (those target the linked account, not the watch).
- When you need the user's intervention, ping them on WhatsApp via `send_message` (in addition to asking in the terminal). This includes: being blocked on a decision only they can make, needing confirmation or approval to proceed with something consequential, or a long-running/background task they asked about has finished.
- Reserve it for genuine "I need you at the keyboard" moments — don't ping for trivial or easily-reversed steps.
- Whenever a cron job, scheduled task, or `/loop` iteration fires or completes, you MUST send a WhatsApp message via `send_message` reporting it — include what ran and its output/result. This is a standing rule: do it automatically every single time, never skip it and never wait to be asked.

# Browser (chrome-devtools MCP)
- The browser is Brave on i3. DevTools reports every tab as visible/focused, so don't use that to find the active tab.
- Before any browser task, find the active tab from the window title (i3 shows the selected tab's title):
  `DISPLAY=${DISPLAY:-:0} i3-msg -t get_tree | jq -r '.. | objects | select(.window_properties.class? == "Brave-browser") | .name | sub(" - Brave$"; "")'`
  Then match it to `list_pages` titles and `select_page` that one. If several pages share the title, compare URLs or ask.
- By default, work on the active tab. Only switch tabs when the user says so.

# Web search (camofox MCP)
- For any web search or "look up / current / latest" question, go straight to the `camofox` MCP (load its tools via ToolSearch "camofox"). Never WebFetch/curl search engines (they serve bot captchas) and never answer from memory. Open web pages in camofox too (the user watches the browser); `WebFetch`/curl only for raw files and JSON APIs.
- Flow: `camofox_create_tab` with a search URL → `camofox_snapshot` → open the best results → `camofox_close_tab`.
- Search URLs: `https://www.google.com/search?q=…`, `https://search.brave.com/search?q=…`, `https://html.duckduckgo.com/html/?q=…`, `https://www.startpage.com/do/search?q=…`, `https://www.bing.com/search?q=…`. For news, current events, prices, or contested/political topics ALWAYS search at least 2 engines (e.g. Google + Brave) and cross-check before answering.
- Server is the `camofox` systemd user service on 127.0.0.1:9377; if tools fail, check `systemctl --user status camofox`.

# Subagents on any mux model
- The Agent tool's `model` param only accepts `sonnet|opus|haiku|fable` — any other value (e.g. `deepseek/deepseek-flash`) fails schema validation.
- To run a subagent on an arbitrary ClaudeMux model (`<provider>/<model>`), write `~/.claude/agents/<name>.md` with frontmatter `name`, `description`, and `model: <provider>/<model>` (example: `~/.claude/agents/deepseek-flash.md`), then call Agent with `subagent_type: <name>` and no `model`.
- New agent types hot-load mid-session — no restart needed. It can take a moment; if Agent says `Agent type '<name>' not found`, wait for the system notice that it became available, then retry.
- The `model` field in the current session's env is overwritten per subagent from this frontmatter; models route through ClaudeMux at 127.0.0.1:8787.

@RTK.md
