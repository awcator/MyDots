# MyDots
ArchLinux i3 dot files

<img src="https://www.hackthebox.eu/badge/image/42481" alt="Hack The Box">

## Install

Run `./install.sh` as your normal user. It links tracked dotfiles into your
home directory, so edits in either location update the same file. Existing
destinations are backed up by default; the installer asks where to save them.
It copies a file when a symlink cannot be created. MCP server directories are
linked as units so their local dependencies and compiled binaries stay
available. The i3 wallpaper is linked to `~/Pictures/nice.jpg`.

On the repo's original host, the installer asks separately before copying
machine-specific `etc/` files to `/etc` with sudo. On another host, it skips
them unless you pass `--with-etc`. Review disk and boot settings first. The
tracked Claude MCP settings are merged into `~/.claude.json` using `jq`.
The repo's `.codex/` configuration is linked to matching paths under
`~/.codex/`, including agents, hooks, and individual skills. Runtime state
and bundled system skills stay in place.

Use `./install.sh --dry-run` to preview changes. Noninteractive runs use the
default answers: back up conflicts and skip `/etc`. A fresh clone still
needs the MCP servers' runtime dependencies and the two Git submodule
checkouts; the installer does not build or fetch them. Some configurations
contain `/home/awcator` and need editing for a different user.
