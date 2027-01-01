#!/usr/bin/env python3
"""UserPromptSubmit hook: keep the session title in sync with the conversation.

Reads the hook JSON on stdin, digests the transcript plus the new prompt, asks
the configured fast model for a concise title, and prints a UserPromptSubmit
hookSpecificOutput carrying sessionTitle. Claude Code applies that field itself
(transcript custom-title, session metadata, tab title).

Throttled: skips the very first prompt (native first title), then runs once
per CLAUDE_TITLE_MIN_NEW_MSGS new user messages and at most once per
CLAUDE_TITLE_MIN_INTERVAL_S seconds. A user-chosen custom title is left alone.
"""
import fcntl
import json
import os
import re
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.realpath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from session_context import read_custom_title, read_title

HOME = os.path.expanduser('~')
D = os.environ.get('CLAUDE_VOICE_DIR', f'{HOME}/.local/share/claude-voice')
STATE_FILE = f'{D}/title-state.json'
LOCK_FILE = f'{D}/title-state.lock'
META_FILE = f'{D}/auto-title.meta'
MIN_NEW_USER_MSGS = int(os.environ.get('CLAUDE_TITLE_MIN_NEW_MSGS', '3'))
MIN_INTERVAL_S = float(os.environ.get('CLAUDE_TITLE_MIN_INTERVAL_S', '90'))
START_AFTER_MSGS = int(os.environ.get('CLAUDE_TITLE_START_AFTER_MSGS', '2'))
MAX_TITLE_LEN = 60
LLM_TIMEOUT = float(os.environ.get('CLAUDE_TITLE_TIMEOUT', '10'))

SYSTEM_PROMPT = (
    "You name Claude Code sessions. Given the conversation, write one concise "
    "session title: 2-6 words, Title Case, no quotes, no trailing period, no "
    "emoji. Name the main subject of the whole conversation, using concrete "
    "technical terms and names from it. Keep technical terms and code "
    "identifiers in their original form. Write the title in the predominant "
    "language of the user's messages. If <current_title> already names the "
    "session accurately, return it unchanged. Return ONLY the title."
)

TAG_RE = re.compile(r'<(system-reminder|local-command-caveat|command-name|command-message|command-args|environment|context)>.*?</\1>', re.S | re.I)
WS_RE = re.compile(r'\s+')


def clean_text(text, limit):
    text = TAG_RE.sub(' ', text or '')
    text = WS_RE.sub(' ', text).strip()
    if len(text) > limit:
        text = text[:limit - 1].rstrip() + '…'
    return text


def read_conversation(transcript_path):
    """Return (user_texts, assistant_texts) in order from a transcript JSONL."""
    users, assistants = [], []
    try:
        stream = open(transcript_path, 'r', encoding='utf-8', errors='replace')
    except OSError:
        return users, assistants
    with stream:
        for line in stream:
            if '"user"' not in line and '"assistant"' not in line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            kind = rec.get('type')
            msg = rec.get('message') or {}
            content = msg.get('content')
            if isinstance(content, str):
                texts = [content]
            elif isinstance(content, list):
                texts = [b.get('text', '') for b in content if isinstance(b, dict) and b.get('type') == 'text']
            else:
                texts = []
            joined = ' '.join(t for t in texts if t)
            if not joined.strip():
                continue
            if kind == 'user':
                if rec.get('isMeta') or joined.lstrip().startswith('[Request interrupted'):
                    continue
                users.append(joined)
            elif kind == 'assistant':
                assistants.append(joined)
    return users, assistants


def build_digest(users, assistants):
    """Head+tail digest of the conversation (~10k chars max)."""
    user_bits = [clean_text(u, 180) for u in users if not u.lstrip().startswith('[Request interrupted')]
    user_bits = [u for u in user_bits if u]
    if len(user_bits) > 40:
        user_bits = user_bits[:8] + [f'… ({len(user_bits) - 40} earlier messages omitted)'] + user_bits[-32:]
    asst_bits = [clean_text(a, 220) for a in assistants[-10:]]
    asst_bits = [a for a in asst_bits if a]

    lines = ['User messages:']
    lines += [f'- {u}' for u in user_bits]
    if asst_bits:
        lines.append('Recent assistant replies:')
        lines += [f'- {a}' for a in asst_bits]
    return '\n'.join(lines)


def sanitize_title(raw):
    if not isinstance(raw, str):
        return ''
    t = raw.strip().splitlines()[0] if raw.strip() else ''
    t = re.sub(r'^(?:session\s+)?title\s*[:\-]\s*', '', t, flags=re.I)
    t = t.strip(' "\'`*_#')
    t = WS_RE.sub(' ', t).strip()
    t = t.rstrip('.').strip()
    if len(t) > MAX_TITLE_LEN:
        t = t[:MAX_TITLE_LEN].rsplit(' ', 1)[0].rstrip(' ,;:-')
    return t


def call_llm(current_title, digest):
    base = (os.environ.get('ANTHROPIC_BASE_URL') or 'http://127.0.0.1:8787').rstrip('/')
    model = (os.environ.get('ANTHROPIC_SMALL_FAST_MODEL')
             or os.environ.get('ANTHROPIC_DEFAULT_HAIKU_MODEL')
             or os.environ.get('ANTHROPIC_MODEL') or 'claude-haiku-4-5')
    token = os.environ.get('ANTHROPIC_AUTH_TOKEN') or os.environ.get('ANTHROPIC_API_KEY') or 'dummy'
    body = {
        'model': model,
        'max_tokens': 400,
        'system': SYSTEM_PROMPT,
        'messages': [{
            'role': 'user',
            'content': (f'<current_title>{current_title or ""}</current_title>\n'
                        f'<conversation>\n{digest}\n</conversation>'),
        }],
    }
    req = urllib.request.Request(
        base + '/v1/messages',
        data=json.dumps(body).encode('utf-8'),
        headers={
            'content-type': 'application/json',
            'x-api-key': token,
            'anthropic-version': '2023-06-01',
            'user-agent': 'claude-title-hook/1.0',
        },
    )
    with urllib.request.urlopen(req, timeout=LLM_TIMEOUT) as resp:
        data = json.loads(resp.read().decode('utf-8', 'replace'))
    for block in data.get('content') or []:
        if isinstance(block, dict) and block.get('type') == 'text':
            title = sanitize_title(block.get('text', ''))
            if title:
                return title
    return ''


def load_state():
    try:
        with open(STATE_FILE, encoding='utf-8') as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state):
    try:
        os.makedirs(D, exist_ok=True)
        tmp = STATE_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(state, f)
        os.replace(tmp, STATE_FILE)
    except OSError:
        pass


def should_run(entry, user_count, now):
    if not entry:
        return user_count >= START_AFTER_MSGS
    if user_count < int(entry.get('count', 0)) + MIN_NEW_USER_MSGS:
        return False
    return now - float(entry.get('ts', 0)) >= MIN_INTERVAL_S


def is_user_custom_title(transcript_path, entry):
    """True when the transcript's custom title was not written by this hook."""
    custom = read_custom_title(transcript_path)
    if not custom:
        return False
    return not entry or entry.get('title') != custom


def main(stdin=None, stdout=None):
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    try:
        raw = stdin.read()
        hook = json.loads(raw) if raw and raw.strip() else {}
    except (OSError, ValueError):
        return 0
    if not isinstance(hook, dict):
        return 0
    tp = hook.get('transcript_path')
    sid = hook.get('session_id') or ''
    if not tp or not sid:
        return 0

    os.makedirs(D, exist_ok=True)
    try:
        lock = open(LOCK_FILE, 'w')
    except OSError:
        return 0
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
        except OSError:
            pass
        now = time.time()
        state = load_state()
        entry = state.get(sid) if isinstance(state.get(sid), dict) else None
        if is_user_custom_title(tp, entry):
            return 0
        if entry and now - float(entry.get('ts', 0)) < MIN_INTERVAL_S:
            return 0
        users, assistants = read_conversation(tp)
        prompt = (hook.get('prompt') or '').strip()
        if prompt and (not users or users[-1].strip() != prompt):
            users.append(prompt)
        user_count = len(users)
        if not should_run(entry, user_count, now):
            return 0
        digest = build_digest(users, assistants)
        if not digest.strip() or not users:
            return 0
        current = read_title(tp) or ''
        try:
            title = call_llm(current, digest)
        except Exception as exc:  # network/model errors must never break the turn
            base = dict(entry) if entry else {'count': max(0, user_count - MIN_NEW_USER_MSGS)}
            base['ts'] = now  # back off for MIN_INTERVAL_S before retrying
            state[sid] = base
            save_state(state)
            try:
                with open(META_FILE, 'a', encoding='utf-8') as log:
                    log.write(f'{now:.0f} {sid} title call failed: {exc}\n')
            except OSError:
                pass
            return 0
        if not title:
            return 0
        state[sid] = {'count': user_count, 'ts': now, 'title': title}
        save_state(state)
        if title != current:
            out = {
                'hookSpecificOutput': {
                    'hookEventName': 'UserPromptSubmit',
                    'sessionTitle': title,
                }
            }
            stdout.write(json.dumps(out, ensure_ascii=False) + '\n')
            stdout.flush()
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
