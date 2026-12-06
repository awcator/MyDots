#!/usr/bin/env bash
# Link tracked dotfiles into the user's home. Copy machine-specific /etc files.
set -euo pipefail

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo_host=$(< "$repo/etc/hostname")
dry_run=false
with_etc=false

usage() {
    cat <<'EOF'
Usage: ./install.sh [--dry-run] [--with-etc]

  --dry-run    Show changes without writing anything
  --with-etc   Copy the repo's machine-specific etc/ files to /etc

Existing files are backed up by default. Run as your normal user; sudo is
requested only when installing /etc files.
EOF
}

for arg in "$@"; do
    case "$arg" in
        --dry-run) dry_run=true ;;
        --with-etc) with_etc=true ;;
        -h|--help) usage; exit 0 ;;
        *) printf 'Unknown option: %s\n' "$arg" >&2; usage >&2; exit 1 ;;
    esac
done

if (( EUID == 0 )); then
    printf 'Run this as your normal user, not with sudo. The script uses sudo for /etc.\n' >&2
    exit 1
fi
command -v git >/dev/null || { printf 'git is required to list tracked files.\n' >&2; exit 1; }
git -C "$repo" rev-parse --is-inside-work-tree >/dev/null || {
    printf 'Cannot read the Git repo at %s.\n' "$repo" >&2
    exit 1
}

backup=true
backup_dir="$HOME/.dotfiles_backup_$(date +%Y%m%d_%H%M%S)_$$"
if [[ -t 0 ]]; then
    read -r -p 'Back up existing files before replacing them? [Y/n] ' answer
    [[ ${answer,,} == n || ${answer,,} == no ]] && backup=false
    if [[ $backup == true ]]; then
        read -r -p "Backup directory [$backup_dir]: " answer
        backup_dir=${answer:-$backup_dir}
    fi
    if [[ $with_etc == false && $(uname -n) == "$repo_host" ]]; then
        printf 'The repo contains machine-specific /etc files (hostname, fstab, boot settings).\n'
        read -r -p 'Copy those files to /etc too? [y/N] ' answer
        [[ ${answer,,} == y || ${answer,,} == yes ]] && with_etc=true
    fi
fi
if [[ $with_etc == false && $(uname -n) != "$repo_host" ]]; then
    printf 'Skipping /etc: this host differs from %s (use --with-etc to override).\n' "$repo_host"
fi

if [[ $backup == true ]]; then
    case "$backup_dir" in
        '~') backup_dir=$HOME ;;
        '~/'*) backup_dir="$HOME/${backup_dir#\~/}" ;;
    esac
    [[ $backup_dir == /* ]] || { printf 'Backup directory must be an absolute path.\n' >&2; exit 1; }
    case "$backup_dir/" in
        "$repo/"*) printf 'Choose a backup directory outside the repo.\n' >&2; exit 1 ;;
    esac
else
    printf 'Existing destinations will be replaced without a backup.\n'
fi

if [[ $with_etc == true && $dry_run == false ]]; then
    command -v sudo >/dev/null || { printf 'sudo is required to install /etc files.\n' >&2; exit 1; }
fi

printf 'Repo: %s\nHome: %s\n' "$repo" "$HOME"
[[ $backup == true ]] && printf 'Backup: %s\n' "$backup_dir"
[[ $with_etc == true ]] && printf 'System files: /etc enabled\n'

# Save the original only when a destination actually needs changing.
save_original() {
    local dest=$1 backup_path=$2 method=$3
    [[ -e $dest || -L $dest ]] || return 0
    if [[ $backup == true ]]; then
        [[ ! -e $backup_path && ! -L $backup_path ]] || {
            printf 'Backup path already exists: %s\n' "$backup_path" >&2
            return 1
        }
        if [[ $method == sudo ]]; then
            sudo mkdir -p -- "$(dirname -- "$backup_path")"
            sudo cp -a -- "$dest" "$backup_path"
        else
            mkdir -p -- "$(dirname -- "$backup_path")"
            mv -- "$dest" "$backup_path"
        fi
        printf 'BACKUP %s -> %s\n' "$dest" "$backup_path"
    elif [[ $method == sudo ]]; then
        sudo rm -f -- "$dest"
    else
        rm -rf -- "$dest"
    fi
}

link_home() {
    local rel=$1 target_rel=${2:-$1} src="$repo/$1" dest="$HOME/${2:-$1}" parent
    [[ -e $src ]] || { printf 'SKIP missing source: %s\n' "$src" >&2; return; }
    [[ -e $dest && $dest -ef $src ]] && return
    parent=$(realpath -m -- "$(dirname -- "$dest")")
    case "$parent/" in
        "$repo/"*) printf 'SKIP destination parent points into repo: %s\n' "$dest" >&2; return ;;
    esac
    if [[ $dry_run == true ]]; then
        printf 'LINK   %s -> %s\n' "$dest" "$src"
        return
    fi
    mkdir -p -- "$(dirname -- "$dest")"
    save_original "$dest" "$backup_dir/home/$target_rel" user
    if ln -s -- "$src" "$dest"; then
        printf 'LINK   %s -> %s\n' "$dest" "$src"
    else
        cp -a -- "$src" "$dest"
        printf 'COPY   %s -> %s (symlink unavailable)\n' "$src" "$dest"
    fi
}

render_etc() {
    local home user uid gid
    home=$(printf '%s' "$HOME" | sed 's/[\\&|]/\\&/g')
    user=$(printf '%s' "$(id -un)" | sed 's/[\\&|]/\\&/g')
    uid=$(id -u)
    gid=$(id -g)
    sed -e "s|@HOME@|$home|g" -e "s|@USER@|$user|g" \
        -e "s|@UID@|$uid|g" -e "s|@GID@|$gid|g" "$1"
}

copy_etc() {
    local rel=$1 src="$repo/$1" dest="/$1" tmp mode
    [[ -f $src ]] || { printf 'SKIP missing source: %s\n' "$src" >&2; return; }
    tmp=$(mktemp)
    render_etc "$src" > "$tmp"
    chmod --reference="$src" "$tmp"
    mode=$(stat -c %a -- "$src")
    if [[ ! -L $dest && -f $dest && $(stat -c '%a %u:%g' -- "$dest") == "$mode 0:0" ]] \
        && git diff --no-index --quiet -- "$tmp" "$dest"; then
        rm -f -- "$tmp"
        return
    fi
    if [[ -d $dest && ! -L $dest ]]; then
        printf 'SKIP directory at file destination: %s\n' "$dest" >&2
        rm -f -- "$tmp"
        return
    fi
    if [[ $dry_run == true ]]; then
        printf 'COPY   %s -> %s\n' "$src" "$dest"
        rm -f -- "$tmp"
        return
    fi
    save_original "$dest" "$backup_dir/$rel" sudo
    [[ -L $dest ]] && sudo rm -f -- "$dest"
    sudo install -D -o root -g root -m "$mode" -- "$tmp" "$dest"
    rm -f -- "$tmp"
    printf 'COPY   %s -> %s\n' "$src" "$dest"
}

# Claude stores other state in ~/.claude.json, so only merge the tracked MCP block.
merge_claude_mcp() {
    local src="$repo/.claude/claude.json.mcpServers" dest="$HOME/.claude.json" tmp
    [[ -f $src ]] || return
    command -v jq >/dev/null || { printf 'SKIP Claude MCP settings: jq is required\n' >&2; return; }
    tmp=$(mktemp)
    if [[ -f $dest ]]; then
        jq --arg h "$HOME" --slurpfile m "$src" \
            '.mcpServers = ((.mcpServers // {}) * ($m[0] | walk(if type == "string" then (split("@HOME@") | join($h)) else . end)))' \
            "$dest" > "$tmp"
    else
        jq --arg h "$HOME" \
            '{mcpServers: walk(if type == "string" then (split("@HOME@") | join($h)) else . end)}' \
            "$src" > "$tmp"
    fi
    if [[ -f $dest ]] && git diff --no-index --quiet -- "$tmp" "$dest"; then
        rm -f -- "$tmp"
        return
    fi
    if [[ $dry_run == true ]]; then
        printf 'MERGE  %s -> %s\n' "$src" "$dest"
    else
        save_original "$dest" "$backup_dir/home/.claude.json" user
        install -m 600 -- "$tmp" "$dest"
        printf 'MERGE  %s -> %s\n' "$src" "$dest"
    fi
    rm -f -- "$tmp"
}

# Git's list keeps local caches, secrets, and generated files out of the install.
git -C "$repo" ls-files -z | while IFS= read -r -d '' rel; do
    case "$rel" in
        .env|.env.*|.gitignore|.githooks/*|README.md|install.sh|nice.jpg|docs/*|scripts/*|strata/*)
            continue ;;
        .claude/claude.json.mcpServers|.claude/mcp-servers/*|.codex/*) continue ;;
        etc/*) [[ $with_etc == true ]] && copy_etc "$rel" ;;
        *) link_home "$rel" ;;
    esac
done

for server in "$repo"/.claude/mcp-servers/*; do
    [[ -d $server ]] && link_home "${server#"$repo"/}"
done
# Mirror Codex config paths; keep runtime state and bundled skills in ~/.codex.
for config in AGENTS.md config.toml agents hooks.json hooks; do
    link_home ".codex/$config"
done
for skill in "$repo"/.codex/skills/*; do
    [[ -e $skill ]] && link_home "${skill#"$repo"/}"
done
link_home nice.jpg Pictures/nice.jpg
merge_claude_mcp
printf 'Done.\n'
