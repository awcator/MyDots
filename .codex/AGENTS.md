# User instructions migrated from Claude Code

## Git
- Never add AI attribution, including Co-Authored-By lines, to commit messages or pull requests.
- Never commit or push unless the user explicitly asks.

## Browser and research
- The Brave browser is shared. Before browser work, identify the active tab from the selected i3 window title, then match it to browser MCP page titles; work in the active tab unless the user asks to switch.
- Use the configured camofox MCP for web searches and page reading. For current, latest, or contested topics, search multiple engines and cross-check primary sources. Use fetch/curl only for raw files and machine APIs.
- Use the `awcatorresearch` or `researcher` skill for broad research that needs multiple angles and cross-checking.

## WhatsApp
- A configured WhatsApp MCP can contact the user's watch number. Use it only when the user needs to intervene, or when a user-requested scheduled/background task completes; don't message for routine updates.

## General
- Keep the solution minimal while fully understanding the problem. Prefer existing helpers, standard library, and platform features before adding dependencies or abstractions.

## Claude compatibility
- Claude `Agent` instructions use Codex subagents; `Bash` uses the shell execution tool; `Read`, `Glob`, and `Grep` use file reads, `rg --files`, and `rg`; `Edit`/`Write` use patch or file tools.
- Claude `ToolSearch` means discover the corresponding available MCP tool. Tool names can differ; inspect the available tools before calling them.
- Claude JavaScript `Workflow` files require Claude's runtime. Use the native `researcher` skill and agent for `awcatorresearch`; the original workflow remains linked in the skill's references.
- Enabled Claude Ponytail skills are available as Codex skills. Claude-specific plugin loaders, settings keys, and model identifiers do not transfer directly.
