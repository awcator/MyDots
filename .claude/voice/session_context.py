#!/usr/bin/env python3
"""Describe and prefix replies by Claude Code session (stdlib only)."""

import json
import os
import sys
import time

DEFAULT_PROJECTS_DIR = "~/.claude/projects"
DEFAULT_PREFIX_TEMPLATE = "From session: {title}. "
CHUNK_SIZE = 64 * 1024


def _projects_dir(projects_dir=None):
    raw = DEFAULT_PROJECTS_DIR if projects_dir is None else projects_dir
    return os.path.expanduser(os.fsdecode(os.fspath(raw)))


def _safe_path(value):
    if not value:
        return None
    try:
        return os.fsdecode(os.fspath(value))
    except TypeError:
        return None


def find_transcript(session_id, projects_dir=None):
    """Find <session_id>.jsonl under projects_dir/*/ (main sessions only)."""
    if session_id is None:
        return None
    sid = str(session_id)
    if not sid or sid in (".", "..") or "/" in sid or "\\" in sid:
        return None
    base = _projects_dir(projects_dir)
    target = sid + ".jsonl"
    try:
        with os.scandir(base) as entries:
            directories = sorted(
                entry.path
                for entry in entries
                if entry.name != "subagents" and entry.is_dir()
            )
    except OSError:
        return None
    for directory in directories:
        candidate = os.path.join(directory, target)
        try:
            if os.path.isfile(candidate):
                return candidate
        except OSError:
            continue
    return None


def _iter_lines_reverse(stream, chunk_size=CHUNK_SIZE):
    """Yield lines from the end of a binary stream, newest line first."""
    stream.seek(0, os.SEEK_END)
    pos = stream.tell()
    tail = b""
    while pos > 0:
        step = min(chunk_size, pos)
        pos -= step
        stream.seek(pos)
        data = stream.read(step) + tail
        parts = data.split(b"\n")
        tail = parts[0]
        for line in reversed(parts[1:]):
            yield line
    if tail:
        yield tail


def _latest_titles(transcript_path):
    """Return (latest aiTitle, latest customTitle), skipping empty/malformed rows."""
    path = _safe_path(transcript_path)
    if not path:
        return None, None
    ai = custom = None
    try:
        with open(path, "rb") as stream:
            for raw_line in _iter_lines_reverse(stream, CHUNK_SIZE):
                if ai is not None and custom is not None:
                    break
                if b"aiTitle" not in raw_line and b"customTitle" not in raw_line:
                    continue
                try:
                    record = json.loads(raw_line)
                except (ValueError, UnicodeDecodeError):
                    continue
                if not isinstance(record, dict):
                    continue
                if custom is None:
                    value = record.get("customTitle")
                    if isinstance(value, str) and value.strip():
                        custom = value.strip()
                if ai is None:
                    value = record.get("aiTitle")
                    if isinstance(value, str) and value.strip():
                        ai = value.strip()
    except OSError:
        return None, None
    return ai, custom


def read_custom_title(transcript_path):
    """Return the latest non-empty customTitle, or None."""
    return _latest_titles(transcript_path)[1]


def read_title(transcript_path):
    """Return the effective session title: latest customTitle, else latest aiTitle."""
    ai, custom = _latest_titles(transcript_path)
    return custom or ai


def _decode_project_folder(folder):
    if not folder:
        return None
    name = folder.strip()
    if not name or name in (".", ".."):
        return None
    if name.startswith("-"):
        parts = [part for part in name.lstrip("-").split("-") if part]
        return parts[-1] if parts else None
    return name


def _project_from_transcript(transcript_path):
    path = _safe_path(transcript_path)
    if not path:
        return None
    parent = os.path.basename(os.path.dirname(os.path.normpath(path)))
    return _decode_project_folder(parent)


def _project_from_cwd(cwd):
    path = _safe_path(cwd)
    if not path:
        return None
    base = os.path.basename(os.path.normpath(path))
    if base in ("", ".", os.sep):
        return None
    return base


def active_session_count(window_s=900, projects_dir=None):
    """Count recently modified main-session JSONL files."""
    env_window = os.environ.get("CLAUDE_VOICE_MULTI_SESSION_WINDOW")
    if env_window is not None:
        try:
            window_s = float(env_window)
        except (TypeError, ValueError):
            pass
    try:
        window = float(window_s)
    except (TypeError, ValueError):
        window = 900.0

    base = _projects_dir(projects_dir)
    now = time.time()
    seen = set()
    try:
        with os.scandir(base) as project_entries:
            for project in project_entries:
                if project.name == "subagents":
                    continue
                try:
                    if not project.is_dir():
                        continue
                    with os.scandir(project.path) as entries:
                        for entry in entries:
                            if not entry.name.endswith(".jsonl"):
                                continue
                            try:
                                if not entry.is_file():
                                    continue
                                stat_result = entry.stat()
                            except OSError:
                                continue
                            if now - stat_result.st_mtime > window:
                                continue
                            key = os.path.realpath(entry.path)
                            if key not in seen:
                                seen.add(key)
                except OSError:
                    continue
    except OSError:
        return 0
    return len(seen)


def session_info(transcript_path=None, session_id=None, cwd=None, projects_dir=None):
    """Return metadata and active session count for one session."""
    tp = _safe_path(transcript_path)
    sid = str(session_id).strip() if session_id is not None else None
    if not sid:
        sid = None
    if not tp and sid:
        tp = find_transcript(sid, projects_dir)
    if not sid and tp:
        base = os.path.basename(os.path.normpath(tp))
        if base.endswith(".jsonl"):
            sid = base[:-6] or None
        elif base:
            sid = base

    project = _project_from_cwd(cwd) or _project_from_transcript(tp)
    title = read_title(tp)
    if not title:
        title = project
    if not title and sid:
        title = "session " + sid[:6]
    if not title:
        title = ""

    return {
        "session_id": sid,
        "transcript_path": tp,
        "title": title,
        "project": project,
        "active_count": active_session_count(projects_dir=projects_dir),
    }


def session_prefix(transcript_path=None, session_id=None, cwd=None, projects_dir=None):
    """Return the spoken prefix only when more than one session is active."""
    info = session_info(transcript_path, session_id, cwd, projects_dir=projects_dir)
    if info["active_count"] <= 1:
        return ""
    title = (info["title"] or "").strip()
    if not title:
        return ""
    template = os.environ.get("CLAUDE_VOICE_SESSION_PREFIX") or DEFAULT_PREFIX_TEMPLATE
    try:
        return template.format(title=title)
    except (KeyError, IndexError, ValueError):
        return DEFAULT_PREFIX_TEMPLATE.format(title=title)


def _read_hook(stdin):
    try:
        raw = stdin.read()
    except (OSError, ValueError):
        return {}
    if not raw or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def main(argv=None, stdin=None, stdout=None):
    args = list(sys.argv[1:] if argv is None else argv)
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    if not args or args[0] not in ("prefix", "info"):
        sys.stderr.write("usage: session_context.py {prefix|info}\n")
        return 2

    hook = _read_hook(stdin)
    transcript_path = hook.get("transcript_path")
    session_id = hook.get("session_id")
    cwd = hook.get("cwd")

    if args[0] == "prefix":
        prefix = session_prefix(transcript_path, session_id, cwd)
        if prefix:
            stdout.write(prefix + "\n")
    else:
        info = session_info(transcript_path, session_id, cwd)
        stdout.write(json.dumps(info, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
