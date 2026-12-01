#!/usr/bin/env bash
# install.sh — Sync & deploy dotfiles from this repo to $HOME
#
# Usage:
#   ./install.sh                 # Sync system→repo, then deploy repo→system
#                                # (sync only updates files already tracked in the repo;
#                                #  it never adds new files)
#   ./install.sh --prefer-repo   # Force repo versions (skip sync, remove existing)
#   ./install.sh --sync-only     # Only copy newer system files into repo
#   ./install.sh --link-only     # Only deploy repo files (symlink home, copy /etc)
#   ./install.sh --dry-run       # Show what would happen, change nothing
#   ./install.sh --verify        # Run Docker-based verification after install
#   ./install.sh --with-etc      # Also sync/deploy etc/* on a host other than etc/hostname
#
# etc/* (fstab, grub, nvidia, pam...) is machine-specific: it is only synced/copied
# when this host's name matches the repo's etc/hostname, or with --with-etc.
# @HOME@ @USER@ @UID@ @GID@ in etc files are filled in on deploy and restored on sync.

set -euo pipefail

# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────

DOTDIR="$(cd "$(dirname "$0")" && pwd)"
BACKUP_DIR="$HOME/.dotfiles_backup_$(date +%Y%m%d_%H%M%S)"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
BOLD='\033[1m'
RESET='\033[0m'

# Flags
DO_SYNC=true
DO_LINK=true
DO_VERIFY=false
DRY_RUN=false
WITH_ETC=false
PREFER="local"  # "local" or "repo"

# ─────────────────────────────────────────────────────────────────────────────
# Parse arguments
# ─────────────────────────────────────────────────────────────────────────────

for arg in "$@"; do
    case "$arg" in
        --sync-only)    DO_SYNC=true; DO_LINK=false ;;
        --link-only)    DO_SYNC=false; DO_LINK=true ;;
        --verify)       DO_VERIFY=true ;;
        --dry-run)      DRY_RUN=true ;;
        --with-etc)     WITH_ETC=true ;;
        --prefer-local) PREFER="local" ;;
        # Repo wins: skip the sync phase entirely so the system's current
        # files don't overwrite the fixed repo versions before linking.
        --prefer-repo)  PREFER="repo"; DO_SYNC=false ;;
        --help|-h)
            echo "Usage: $0 [OPTIONS]"
            echo ""
            echo "Options:"
            echo "  --sync-only     Only sync system files → repo (no deploy; tracked files only)"
            echo "  --link-only     Only deploy repo files (no sync)"
            echo "  --prefer-local  Keep local files when conflicts exist (default)"
            echo "  --prefer-repo   Force repo versions (skips sync), removing existing files"
            echo "  --verify        Run Docker archlinux verification after install"
            echo "  --dry-run       Show what would be done without changing anything"
            echo "  --with-etc      Sync/deploy etc/* even if hostname != repo etc/hostname"
            echo "                  (etc/* holds disk UUIDs, grub, drivers: can break boot)"
            echo ""
            echo "Default: sync + deploy, prefer local"
            exit 0
            ;;
        *) echo "Unknown option: $arg"; exit 1 ;;
    esac
done

# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

log_info()    { echo -e "${BLUE}[INFO]${RESET} $*"; }
log_sync()    { echo -e "${CYAN}[SYNC]${RESET} $*"; }
log_link()    { echo -e "${GREEN}[LINK]${RESET} $*"; }
log_ok()      { echo -e "${GREEN}[OK]${RESET}   $*"; }
log_warn()    { echo -e "${YELLOW}[WARN]${RESET} $*"; }
log_skip()    { echo -e "${YELLOW}[SKIP]${RESET} $*"; }
log_new()     { echo -e "${GREEN}[NEW]${RESET}  $*"; }
log_diff()    { echo -e "${RED}[DIFF]${RESET} $*"; }
log_dry()     { echo -e "${YELLOW}[DRY-RUN]${RESET} $*"; }
log_header()  { echo -e "\n${BOLD}═══ $* ═══${RESET}\n"; }

# etc/* is only touched on the machine it came from, unless --with-etc.
ETC_ENABLED=false
if [[ "$WITH_ETC" == true || "$(uname -n)" == "$(cat "$DOTDIR/etc/hostname" 2>/dev/null)" ]]; then
    ETC_ENABLED=true
fi

# Values for @USER@/@HOME@/@UID@/@GID@ placeholders in etc/* (the real user under sudo).
TPL_USER="${SUDO_USER:-$(id -un)}"
TPL_HOME="$HOME"
[[ -n "${SUDO_USER:-}" ]] && TPL_HOME="$(getent passwd "$SUDO_USER" | cut -d: -f6)"
TPL_UID="$(id -u "$TPL_USER")"
TPL_GID="$(id -g "$TPL_USER")"

# ponytail: values are not sed-escaped; fine for normal usernames/home paths (no | & \\).
render_etc_file() {
    sed -e "s|@HOME@|$TPL_HOME|g" -e "s|@USER@|$TPL_USER|g" \
        -e "s|@UID@|$TPL_UID|g" -e "s|@GID@|$TPL_GID|g" "$1"
}

# Reverse of render_etc_file. @USER@/@UID@/@GID@ only in known contexts so
# unrelated text containing the username or 1000 is left alone.
unrender_etc_file() {
    sed -e "s|$TPL_HOME\b|@HOME@|g" \
        -e "s|/run/media/$TPL_USER\b|/run/media/@USER@|g" \
        -e "s|^User $TPL_USER\$|User @USER@|" \
        -e "s|\buid=$TPL_UID\b|uid=@UID@|g" -e "s|\bgid=$TPL_GID\b|gid=@GID@|g" "$1"
}

should_ignore_repo_path() {
    local rel="$1"

    case "$rel" in
        .git|.git/*|.githooks|.githooks/*|docs|docs/*|install.sh|README.md|nice.jpg)
            return 0
            ;;
        .gitignore|.gitmodules)
            return 0
            ;;
        .claude/mcp-servers/*/node_modules|.claude/mcp-servers/*/node_modules/*)
            return 0
            ;;
        .claude/mcp-servers/*/.git|.claude/mcp-servers/*/.git/*)
            return 0
            ;;
        .claude/mcp-servers/*/tts-venv|.claude/mcp-servers/*/tts-venv/*)
            return 0
            ;;
        */node_modules/*|*/__pycache__/*|*/.git/*)
            return 0
            ;;
        *.pyc|*.log|*.sqlite|*.sqlite-shm|*.sqlite-wal)
            return 0
            ;;
        *.pem|*.key|*.crt|*.p12|*.pfx)
            return 0
            ;;
        .env|.env.*|*/.env|*/.env.*)
            return 0
            ;;
        */id_rsa|*/id_ed25519|*/credentials.json|*/auth.json|*/history.jsonl|*/session_index.jsonl)
            return 0
            ;;
        .otp_secrets|*/.otp_secrets)
            return 0
            ;;
        *credentials*|*cache*|*_state.json|*.tmp|*.swp)
            return 0
            ;;
        .claude/mcp-servers)
            return 0
            ;;
        .claude/claude.json.mcpServers)
            return 0
            ;;
    esac

    return 1
}

is_copy_managed_path() {
    local rel="$1"
    [[ "$rel" == etc/* ]]
}

is_mcp_server_path() {
    local rel="$1"
    [[ "$rel" == .claude/mcp-servers/* ]]
}

repo_path_to_home_dest() {
    local rel="$1"
    printf '%s\n' "$HOME/$rel"
}

repo_path_to_system_dest() {
    local rel="$1"
    printf '/%s\n' "$rel"
}

is_repo_managed_file() {
    local rel="$1"
    local abs="$DOTDIR/$rel"

    [[ -f "$abs" ]] || return 1
    should_ignore_repo_path "$rel" && return 1
    is_mcp_server_path "$rel" && return 1
    return 0
}

list_repo_managed_files() {
    local rel abs
    while IFS= read -r -d '' abs; do
        rel="${abs#"$DOTDIR"/}"
        is_repo_managed_file "$rel" || continue
        printf '%s\0' "$rel"
    done < <(find -P "$DOTDIR" \
        \( -path "$DOTDIR/.git" -o -path "$DOTDIR/.claude/mcp-servers" \) -prune -o \
        -type f -print0)
    return 0
}

list_repo_mcp_server_dirs() {
    local server_dir server_name

    [[ -d "$DOTDIR/.claude/mcp-servers" ]] || return 0

    for server_dir in "$DOTDIR/.claude/mcp-servers"/*; do
        [[ -d "$server_dir" ]] || continue
        server_name="$(basename "$server_dir")"
        [[ "$server_name" == node_modules || "$server_name" == .git ]] && continue
        printf '%s\0' "$server_name"
    done
    return 0
}

show_diff() {
    local old_file="$1"
    local new_file="$2"
    diff --color=always -u "$old_file" "$new_file" 2>/dev/null | head -30 || true
}

# Sync a single home-managed file: system → repo (if system version is newer/different)
sync_file() {
    local rel="$1"
    local sys_file
    local repo_file

    sys_file="$(repo_path_to_home_dest "$rel")"
    repo_file="$DOTDIR/$rel"

    # Skip if system file doesn't exist
    if [[ ! -f "$sys_file" ]]; then
        return 0
    fi

    # Skip if it's already a symlink pointing to our repo
    if [[ -L "$sys_file" ]]; then
        local target
        target="$(readlink -f "$sys_file")"
        if [[ "$target" == "$DOTDIR/"* ]]; then
            return
        fi
        log_skip "$HOME/$rel (is a symlink outside repo, skipping sync)"
        return
    fi

    # Both exist — compare
    if ! diff -q "$sys_file" "$repo_file" &>/dev/null; then
        log_diff "$HOME/$rel differs from repo version"
        show_diff "$repo_file" "$sys_file"
        echo ""
        if [[ "$DRY_RUN" == true ]]; then
            log_dry "Would copy: ~/$rel → repo (system version is newer)"
        else
            cp -p "$sys_file" "$repo_file"
            log_sync "Updated repo: $rel (copied system version)"
        fi
    fi
}

sync_system_file() {
    local rel="$1"
    local sys_file
    local repo_file

    sys_file="$(repo_path_to_system_dest "$rel")"
    repo_file="$DOTDIR/$rel"

    [[ -f "$sys_file" ]] || return 0

    if [[ -L "$sys_file" ]]; then
        log_skip "$sys_file (is a symlink, refusing to sync into repo)"
        return
    fi

    if [[ ! -r "$sys_file" ]]; then
        log_skip "$sys_file (not readable without root, skipping sync)"
        return
    fi

    local tmp
    tmp="$(mktemp)"
    unrender_etc_file "$sys_file" > "$tmp"
    if ! diff -q "$tmp" "$repo_file" &>/dev/null; then
        log_diff "$sys_file differs from repo version"
        show_diff "$repo_file" "$tmp"
        echo ""
        if [[ "$DRY_RUN" == true ]]; then
            log_dry "Would copy: $sys_file → repo/$rel"
        else
            cat "$tmp" > "$repo_file"
            log_sync "Updated repo: $rel"
        fi
    fi
    rm -f "$tmp"
}

# Create a symlink: repo → home
link_file() {
    local rel="$1"
    local src="$DOTDIR/$rel"
    local dest
    local dest_dir

    dest="$(repo_path_to_home_dest "$rel")"
    dest_dir="$(dirname "$dest")"

    # Source must exist in repo
    if [[ ! -e "$src" ]]; then
        return
    fi

    if [[ "$DRY_RUN" == true ]]; then
        if [[ -L "$dest" ]]; then
            local current_target
            current_target="$(readlink -f "$dest")"
            if [[ "$current_target" == "$src" || "$current_target" == "$(readlink -f "$src")" ]]; then
                return
            fi
        fi
        log_dry "Would link: ~/$rel → $src"
        return
    fi

    if ! mkdir -p "$dest_dir" 2>/dev/null; then
        log_skip "$HOME/$rel (cannot create parent dir: $dest_dir)"
        return
    fi

    # Already a symlink pointing to the right place
    if [[ -L "$dest" ]]; then
        local current_target
        current_target="$(readlink -f "$dest")"
        if [[ "$current_target" == "$src" || "$current_target" == "$(readlink -f "$src")" ]]; then
            return
        fi
        rm "$dest"
    elif [[ -e "$dest" ]]; then
        if [[ "$PREFER" == "repo" ]]; then
            rm -rf "$dest" 2>/dev/null || sudo rm -rf "$dest" 2>/dev/null || {
                log_skip "$HOME/$rel (cannot remove even with sudo, skipping)"
                return
            }
            log_info "Removed (prefer-repo): ~/$rel"
        else
            mkdir -p "$BACKUP_DIR/$(dirname "$rel")" 2>/dev/null || true
            if ! mv "$dest" "$BACKUP_DIR/$rel" 2>/dev/null; then
                if sudo chattr -i "$dest" 2>/dev/null; then
                    mv "$dest" "$BACKUP_DIR/$rel"
                    log_info "Backed up (removed immutable): ~/$rel → $BACKUP_DIR/$rel"
                else
                    log_skip "$HOME/$rel (cannot move — immutable or permission denied, skipping)"
                    return
                fi
            else
                log_info "Backed up: ~/$rel → $BACKUP_DIR/$rel"
            fi
        fi
    fi

    if ! ln -sf "$src" "$dest" 2>/dev/null; then
        log_skip "$HOME/$rel (cannot create symlink — permission denied)"
        return
    fi
    log_link "$HOME/$rel → $src"
}

copy_system_file() {
    local rel="$1"
    local src="$DOTDIR/$rel"
    local dest
    local dest_dir

    dest="$(repo_path_to_system_dest "$rel")"
    dest_dir="$(dirname "$dest")"

    [[ -f "$src" ]] || return 0

    local rendered
    rendered="$(mktemp)"
    render_etc_file "$src" > "$rendered"
    chmod --reference="$src" "$rendered"
    _copy_system_file "$rel" "$rendered" "$dest" "$dest_dir"
    rm -f "$rendered"
}

_copy_system_file() {
    local rel="$1" src="$2" dest="$3" dest_dir="$4"

    if [[ "$DRY_RUN" == true ]]; then
        if [[ -f "$dest" && ! -L "$dest" ]] && diff -q "$dest" "$src" &>/dev/null; then
            return
        fi
        log_dry "Would copy (sudo): $DOTDIR/$rel → $dest"
        return
    fi

    if [[ -L "$dest" ]]; then
        local backup
        backup="${dest}.bak.$(date +%Y%m%d_%H%M%S)"
        if ! sudo cp -a --no-dereference "$dest" "$backup" 2>/dev/null; then
            log_skip "$dest (cannot back up existing symlink, skipping)"
            return
        fi
        if ! sudo rm "$dest" 2>/dev/null; then
            log_skip "$dest (cannot remove existing symlink, skipping)"
            return
        fi
        log_info "Backed up symlink: $dest → $backup"
    elif [[ -f "$dest" ]]; then
        if diff -q "$dest" "$src" &>/dev/null; then
            return
        fi
        local backup
        backup="${dest}.bak.$(date +%Y%m%d_%H%M%S)"
        if ! sudo cp -p "$dest" "$backup" 2>/dev/null; then
            log_warn "Could not back up $dest (sudo failed)"
        else
            log_info "Backed up: $dest → $backup"
        fi
    elif [[ -e "$dest" ]]; then
        log_skip "$dest (exists and is not a regular file/symlink, skipping)"
        return
    fi

    if ! sudo mkdir -p "$dest_dir" 2>/dev/null; then
        log_skip "$dest (sudo failed creating parent dir)"
        return
    fi

    local tmp_dest="${dest}.tmp.$$"
    # --preserve=mode only: plain cp -p would make /etc files owned by the user.
    if ! sudo cp --preserve=mode "$src" "$tmp_dest" 2>/dev/null || ! sudo mv -f "$tmp_dest" "$dest" 2>/dev/null; then
        sudo rm -f "$tmp_dest" 2>/dev/null || true
        log_skip "$dest (sudo failed — skipping)"
        return
    fi

    log_info "Copied (system): $rel → $dest"
}

# ~/.claude.json is mostly Claude-managed state; only its mcpServers block is tracked.
CLAUDE_JSON="$HOME/.claude.json"
CLAUDE_MCP_REPO="$DOTDIR/.claude/claude.json.mcpServers"

sync_claude_mcp_servers() {
    [[ -f "$CLAUDE_JSON" ]] || return 0
    local tmp
    tmp="$(mktemp)"
    jq --arg h "$HOME" '(.mcpServers // {}) | walk(if type == "string" then (split($h) | join("@HOME@")) else . end)' "$CLAUDE_JSON" > "$tmp" || { rm -f "$tmp"; log_warn "Could not parse $CLAUDE_JSON"; return 0; }
    if [[ -f "$CLAUDE_MCP_REPO" ]] && diff -q "$tmp" "$CLAUDE_MCP_REPO" &>/dev/null; then
        rm -f "$tmp"; return 0
    fi
    log_diff "~/.claude.json mcpServers differs from repo"
    [[ -f "$CLAUDE_MCP_REPO" ]] && show_diff "$CLAUDE_MCP_REPO" "$tmp"
    if [[ "$DRY_RUN" == true ]]; then
        log_dry "Would update: .claude/claude.json.mcpServers"
        rm -f "$tmp"
    else
        mv "$tmp" "$CLAUDE_MCP_REPO"
        log_sync "Updated repo: .claude/claude.json.mcpServers"
    fi
}

link_claude_mcp_servers() {
    [[ -f "$CLAUDE_MCP_REPO" ]] || return 0
    if [[ "$DRY_RUN" == true ]]; then
        log_dry "Would merge .claude/claude.json.mcpServers into ~/.claude.json"
        return 0
    fi
    local tmp
    tmp="$(mktemp)"
    # Repo entries win per server; servers only present locally are kept.
    if [[ -f "$CLAUDE_JSON" ]]; then
        jq --arg h "$HOME" --slurpfile m "$CLAUDE_MCP_REPO" '.mcpServers = ((.mcpServers // {}) * ($m[0] | walk(if type == "string" then (split("@HOME@") | join($h)) else . end)))' "$CLAUDE_JSON" > "$tmp"
    else
        jq --arg h "$HOME" '{mcpServers: walk(if type == "string" then (split("@HOME@") | join($h)) else . end)}' "$CLAUDE_MCP_REPO" > "$tmp"
    fi || { rm -f "$tmp"; log_warn "Failed to merge mcpServers into $CLAUDE_JSON"; return 0; }
    # cat > keeps the original file's inode/permissions
    cat "$tmp" > "$CLAUDE_JSON" && rm -f "$tmp"
    log_link "Merged mcpServers into ~/.claude.json"
}

sync_mcp_server_files() {
    local repo_mcp="$DOTDIR/.claude/mcp-servers"
    local abs rel

    [[ -d "$repo_mcp" ]] || return 0

    log_info "Checking .claude/mcp-servers/..."
    while IFS= read -r -d '' abs; do
        rel="${abs#"$DOTDIR"/}"
        should_ignore_repo_path "$rel" && continue
        sync_file "$rel"
    done < <(find -P "$repo_mcp" \
        \( -path '*/node_modules' -o -path '*/node_modules/*' -o -path '*/.git' -o -path '*/.git/*' -o -name '*venv' \) -prune -o \
        -type f -print0 2>/dev/null)
    return 0
}

link_mcp_server_dirs() {
    local server_name server_dir target

    [[ -d "$DOTDIR/.claude/mcp-servers" ]] || return

    log_info "Linking .claude/mcp-servers/..."
    mkdir -p "$HOME/.claude/mcp-servers"

    while IFS= read -r -d '' server_name; do
        server_dir="$DOTDIR/.claude/mcp-servers/$server_name"
        target="$HOME/.claude/mcp-servers/$server_name"

        if [[ "$DRY_RUN" == true ]]; then
            if [[ -L "$target" ]] && [[ "$(readlink -f "$target")" == "$(readlink -f "$server_dir")" ]]; then
                continue
            fi
            log_dry "Would link mcp-server: $target → $server_dir"
            continue
        fi

        if [[ -L "$target" ]]; then
            if [[ "$(readlink -f "$target")" == "$(readlink -f "$server_dir")" ]]; then
                :
            else
                rm "$target"
                ln -s "$server_dir" "$target"
                log_ok "Linked mcp-server: $server_name"
            fi
        elif [[ -e "$target" ]]; then
            if [[ "$PREFER" == "repo" ]]; then
                rm -rf "$target" || { log_skip "$target (cannot remove, skipping)"; continue; }
                ln -s "$server_dir" "$target"
                log_ok "Linked mcp-server: $server_name"
            else
                mkdir -p "$BACKUP_DIR/.claude/mcp-servers" 2>/dev/null || true
                mv "$target" "$BACKUP_DIR/.claude/mcp-servers/$server_name" || { log_skip "$target (cannot back up, skipping)"; continue; }
                ln -s "$server_dir" "$target"
                log_ok "Linked mcp-server: $server_name"
            fi
        else
            ln -s "$server_dir" "$target"
            log_ok "Linked mcp-server: $server_name"
        fi

        if [[ -f "$target/package-lock.json" ]]; then
            if [[ ! -d "$target/node_modules" ]]; then
                log_info "Installing deps for mcp-server: $server_name"
                (cd "$target" && npm ci --silent 2>/dev/null) || log_warn "npm ci failed for $server_name"
            fi
        elif [[ -f "$target/package.json" && ! -d "$target/node_modules" ]]; then
            log_info "Installing deps for mcp-server: $server_name"
            (cd "$target" && npm install --silent 2>/dev/null) || log_warn "npm install failed for $server_name"
        fi
    done < <(list_repo_mcp_server_dirs)
}

# ─────────────────────────────────────────────────────────────────────────────
# Phase 1: SYNC (system → repo)
# ─────────────────────────────────────────────────────────────────────────────

do_sync() {
    log_header "Phase 1: Syncing system dotfiles → repo"
    local rel

    log_info "Checking managed repo paths..."
    [[ "$ETC_ENABLED" == true ]] || log_skip "etc/* (host '$(uname -n)' is not repo's etc/hostname; use --with-etc)"
    while IFS= read -r -d '' rel; do
        if is_copy_managed_path "$rel"; then
            [[ "$ETC_ENABLED" == true ]] || continue
            sync_system_file "$rel"
        else
            sync_file "$rel"
        fi
    done < <(list_repo_managed_files)

    sync_mcp_server_files
    sync_claude_mcp_servers

    echo ""
    if [[ "$DRY_RUN" == true ]]; then
        log_info "Dry run complete — no files were modified."
    else
        log_info "Sync complete. Review changes with: cd $DOTDIR && git diff"
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# Phase 2: DEPLOY (repo → home/system)
# ─────────────────────────────────────────────────────────────────────────────

do_link() {
    log_header "Phase 2: Deploying repo files (symlink home, copy /etc)"
    local rel

    if [[ "$DRY_RUN" != true ]]; then
        mkdir -p "$BACKUP_DIR"
    fi

    [[ "$ETC_ENABLED" == true ]] || log_skip "etc/* (host '$(uname -n)' is not repo's etc/hostname; use --with-etc)"
    while IFS= read -r -d '' rel; do
        if is_copy_managed_path "$rel"; then
            [[ "$ETC_ENABLED" == true ]] || continue
            copy_system_file "$rel"
        else
            link_file "$rel"
        fi
    done < <(list_repo_managed_files)

    if [[ "$DRY_RUN" != true ]]; then
        chmod +x "$HOME/.claude/statusline.sh" "$HOME/.claude/claude-mirror.sh" 2>/dev/null || true
    fi

    link_mcp_server_dirs
    link_claude_mcp_servers

    if [[ "$DRY_RUN" != true ]]; then
        if ! rmdir "$BACKUP_DIR" 2>/dev/null; then
            log_info "Backups saved to: $BACKUP_DIR"
        fi
    fi

    echo ""
    log_info "Deploy phase complete."
}

# ─────────────────────────────────────────────────────────────────────────────
# Phase 3: DOCKER VERIFICATION
# ─────────────────────────────────────────────────────────────────────────────

do_verify() {
    log_header "Phase 3: Docker Verification (archlinux)"

    if ! command -v docker &>/dev/null; then
        echo -e "${RED}ERROR:${RESET} Docker not found. Install docker to use --verify."
        exit 1
    fi

    log_info "Ensuring archlinux:latest is available..."
    if ! docker image inspect archlinux:latest &>/dev/null; then
        docker pull archlinux:latest
    else
        log_info "archlinux:latest already available locally."
    fi

    log_info "Launching verification container..."

    local verify_script
    verify_script=$(cat <<'INNEREOF'
#!/usr/bin/env bash
set -euo pipefail

DOTDIR="/dotfiles"
export HOME="/home/testuser"
mkdir -p "$HOME"

# Shared helpers are injected from install.sh via declare -f.

ERRORS=0
TOTAL=0

check_link() {
    local rel="$1"
    local path="$HOME/$rel"
    TOTAL=$((TOTAL + 1))

    if [[ -L "$path" ]]; then
        local target expected
        target="$(readlink -f "$path")"
        expected="$(readlink -f "$DOTDIR/$rel")"
        if [[ "$target" == "$expected" ]]; then
            echo "[OK]   $path → $target"
        else
            echo "[BROKEN] $path → $target (expected $expected)"
            ERRORS=$((ERRORS + 1))
        fi
    elif [[ -e "$path" ]]; then
        echo "[NOT LINKED] $path (regular file, not a symlink)"
        ERRORS=$((ERRORS + 1))
    else
        echo "[MISSING] $path"
        ERRORS=$((ERRORS + 1))
    fi
}

echo "=== Running install.sh --link-only inside archlinux container ==="
echo ""
cd "$DOTDIR"
bash ./install.sh --link-only
echo ""
echo "=== Verifying deployed paths ==="
echo ""

# etc/* is skipped: container hostname never matches etc/hostname (see ETC_ENABLED).
while IFS= read -r -d '' rel; do
    is_copy_managed_path "$rel" && continue
    check_link "$rel"
done < <(list_repo_managed_files)

while IFS= read -r -d '' server_name; do
    TOTAL=$((TOTAL + 1))
    path="$HOME/.claude/mcp-servers/$server_name"
    expected="$(readlink -f "$DOTDIR/.claude/mcp-servers/$server_name")"
    if [[ -L "$path" ]] && [[ "$(readlink -f "$path")" == "$expected" ]]; then
        echo "[OK]   $path → $expected"
    else
        echo "[BROKEN] $path mcp-server link missing or wrong"
        ERRORS=$((ERRORS + 1))
    fi
done < <(list_repo_mcp_server_dirs)

echo ""
echo "════════════════════════════════════════════"
echo " Total checked: ${TOTAL}"
echo " Errors: ${ERRORS}"
echo "════════════════════════════════════════════"

if [[ "$ERRORS" -eq 0 ]]; then
    echo "All managed paths verified successfully!"
    exit 0
else
    echo "$ERRORS managed path(s) failed verification."
    exit 1
fi
INNEREOF
)

    local helpers
    helpers="$(declare -f should_ignore_repo_path is_copy_managed_path is_mcp_server_path \
        is_repo_managed_file list_repo_managed_files list_repo_mcp_server_dirs)"

    if docker run --rm \
        --network none \
        --cap-add SYS_ADMIN \
        -v "$DOTDIR:/dotfiles:ro" \
        archlinux:latest \
        bash -c "$helpers"$'\n'"$verify_script"; then
        echo ""
        log_info "Docker verification PASSED!"
    else
        echo ""
        echo -e "${RED}Docker verification FAILED!${RESET}"
        exit 1
    fi
}

# ─────────────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────────────

echo -e "${BOLD}╔══════════════════════════════════════════════╗${RESET}"
echo -e "${BOLD}║     Dotfiles Manager — Sync & Symlink        ║${RESET}"
echo -e "${BOLD}╚══════════════════════════════════════════════╝${RESET}"
echo ""
echo -e "  Repo:  ${CYAN}$DOTDIR${RESET}"
echo -e "  Home:  ${CYAN}$HOME${RESET}"
echo -e "  Flags: sync=${DO_SYNC} link=${DO_LINK} verify=${DO_VERIFY} dry-run=${DRY_RUN} prefer=${PREFER}"
echo ""

if [[ "$DO_SYNC" == true ]]; then
    do_sync
fi

if [[ "$DO_LINK" == true ]]; then
    do_link
fi

if [[ "$DO_VERIFY" == true ]]; then
    do_verify
fi

echo ""
echo -e "${GREEN}${BOLD}Done!${RESET} Open a new terminal or run: ${CYAN}source ~/.bashrc${RESET}"
