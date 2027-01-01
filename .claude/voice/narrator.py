#!/usr/bin/env python3
"""Live voice helper: short varied prompt acknowledgement, then brief periodic progress updates.

- Hook mode (`narrator.py start`): UserPromptSubmit JSON on stdin. Speaks a short
  context-aware acknowledgement immediately (varied, no recent repeats; special pool for
  long prompts; session prefix when multiple Claude sessions are active), then spawns a
  lightweight daemon tailing this session's transcript for 30-60s progress updates.
- Periodic updates use the warm Higgs voice: short thinking summary, latest tool/command
  description, or a generic still-working line. No intermediate text and no final reply
  (the Stop hook speaks the final reply, with the same session prefix).
"""
import base64
import json
import os
import random
import re
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import phrases as P
from session_context import session_prefix

HOME = os.path.expanduser('~')
D = os.environ.get('CLAUDE_VOICE_DIR', f'{HOME}/.local/share/claude-voice')
SAY = os.path.join(HERE, 'higgs-tts.py')
VOICE_ON = f'{HOME}/.claude/voice-on'
VOICE_SPEAKING = f'{HOME}/.claude/voice-speaking'
STATE_FILE = f'{D}/state'
HISTORY = f'{D}/narrator-phrases.txt'
PIDFILE = f'{D}/narrator.pid'
INTERVAL = float(os.environ.get('CLAUDE_VOICE_NARRATE_INTERVAL', '45'))
LOOP_SLEEP = float(os.environ.get('CLAUDE_VOICE_NARRATE_POLL', '0.5'))
THINK_SENTENCES = int(os.environ.get('CLAUDE_VOICE_THINK_SENTENCES', '2'))
KEEP_HISTORY = 16


def classify(prompt):
    p = (prompt or '').strip()
    low = p.lower()
    if len(p) >= 280 or len(p.split()) >= 45:
        return 'long'
    if re.match(r'^(thanks|thank you|thx|cheers|bye|good night|see you)\b', low):
        return 'thanks'
    if re.search(r'\b(fix|bug|error|issue|change|update|edit|write|create|build|commit|push|run|check|find|download|install|open|show|make|move|copy|delete|remove|add|set|test|verify|review|refactor|debug|search|read|save|deploy|clean|revert)\b', low):
        return 'action'
    if p.endswith('?') or re.match(r'^(what|how|why|where|when|who|which|can you|could you|do you|is it|are there)\b', low):
        return 'question'
    return 'general'


def load_history():
    try:
        return [l.rstrip('\n') for l in open(HISTORY, encoding='utf-8') if l.strip()]
    except Exception:
        return []


def save_history(history):
    try:
        os.makedirs(D, exist_ok=True)
        tmp = HISTORY + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write('\n'.join(history[-KEEP_HISTORY:]) + '\n')
        os.replace(tmp, HISTORY)
    except Exception:
        pass


def choose(pool, history, rng=None):
    hist = set(history or [])
    choices = [p for p in pool if p not in hist]
    if not choices:
        choices = list(pool)
    rng = rng or random
    pick = rng.choice(choices)
    save_history(list(history or []) + [pick])
    return pick


def pick_ack(prompt, history=None, rng=None):
    cat = classify(prompt)
    return choose(P.PROMPT_ACKS.get(cat, P.PROMPT_ACKS['general']), history, rng)


def summarize_thinking(text, max_sentences=None):
    if max_sentences is None:
        max_sentences = THINK_SENTENCES
    t = clean_text(text)
    sentences = [s for s in re.split(r'(?<=[.!?])\s+', t) if s]
    return ' '.join(sentences[:max_sentences])


def clean_text(t):
    t = re.sub(r'```.*?```', '', t, flags=re.S)
    t = re.sub(r'`([^`]*)`', lambda m: '`' + m.group(1) + '`' if len(m.group(1)) <= 50 else '', t)
    t = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', t)
    t = re.sub(r'[*#>]', ' ', t)
    return re.sub(r'\s+', ' ', t).strip()


def _short(s, n=90):
    s = re.sub(r'\s+', ' ', str(s or '')).strip()
    return s if len(s) <= n else s[:n - 1].rstrip() + '…'


def describe_tool(name, inp):
    name = name or ''
    inp = inp if isinstance(inp, dict) else {}
    if name in ('Bash', 'bash'):
        desc = inp.get('description') or (inp.get('command') or '').strip().split('\n')[0]
        return f"Next I'm running: {_short(desc, 90)}." if desc else "I'm running a shell command."
    if name in ('Edit', 'Write', 'NotebookEdit', 'MultiEdit'):
        fp = inp.get('file_path') or inp.get('notebook_path') or ''
        return f"I'm updating {os.path.basename(fp)}." if fp else "I'm updating a file."
    if name == 'Read':
        fp = inp.get('file_path') or ''
        return f"I'm reading {os.path.basename(fp)}." if fp else "I'm reading a file."
    if name in ('Grep', 'Glob'):
        return "I'm searching the files."
    if name in ('Agent', 'Task'):
        desc = inp.get('description')
        return f"I'm running a helper task: {_short(desc, 80)}." if desc else "I'm running a helper task."
    if name in ('WebFetch', 'WebSearch'):
        return "I'm looking that up online."
    if name == 'TodoWrite':
        return ''
    if name == 'Skill':
        sk = inp.get('skill')
        return f"I'm using the {sk} skill." if sk else "I'm using a skill."
    if name.startswith('mcp__'):
        return f"I'm using {name.split('__')[-1].replace('_', ' ')}."
    return f"I'm using {name}." if name else "I'm working on it."


def parse_line(line):
    """Return events from one transcript JSONL line: thinking / tool / text / final."""
    events = []
    try:
        d = json.loads(line)
    except Exception:
        return events
    if d.get('type') != 'assistant' or d.get('isSidechain'):
        return events
    m = d.get('message') or {}
    stop = m.get('stop_reason')
    content = m.get('content')
    if not isinstance(content, list):
        return events
    if stop == 'end_turn':
        events.append({'type': 'final'})
        return events
    for x in content:
        if not isinstance(x, dict):
            continue
        if x.get('type') == 'thinking':
            th = (x.get('thinking') or '').strip()
            if len(th) >= 12:
                events.append({'type': 'thinking', 'text': th})
        elif x.get('type') == 'tool_use':
            desc = describe_tool(x.get('name'), x.get('input'))
            if desc:
                events.append({'type': 'tool', 'desc': desc})
    return events


def busy():
    if os.path.exists(VOICE_SPEAKING):
        return True
    try:
        if open(STATE_FILE).read().strip().startswith('listening'):
            return True
    except Exception:
        pass
    return False


def speak_text(text, timeout=120):
    text = clean_text(text)
    if len(text) < 2 or busy() or not os.path.exists(VOICE_ON):
        return False
    try:
        subprocess.run([sys.executable, SAY, 'speak', '--text', text],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=timeout)
        return True
    except Exception:
        return False


def _compose_periodic(last_think, new_think, last_desc, history):
    if new_think and last_think:
        tpl = choose(P.WITH_THINKING, history)
        return tpl.format(think=last_think)
    if last_desc:
        tpl = choose(P.PERIODIC_WITH_DESC, history)
        try:
            return tpl.format(desc=last_desc)
        except Exception:
            return tpl
    return choose(P.PERIODIC_GENERIC, history)


def run(tp, offset, ack_b64='', prefix_b64=''):
    os.makedirs(D, exist_ok=True)
    try:
        open(PIDFILE, 'w').write(str(os.getpid()))
    except Exception:
        pass
    ack = base64.b64decode(ack_b64).decode('utf-8') if ack_b64 else ''
    prefix = base64.b64decode(prefix_b64).decode('utf-8') if prefix_b64 else ''
    started = time.time()
    last_think = None
    new_think = False
    last_desc = None
    buf = b''
    try:
        # immediate acknowledgement (wait briefly if another speech is finishing)
        if ack:
            for _ in range(20):
                if not busy():
                    break
                time.sleep(0.15)
            if not busy():
                speak_text(prefix + ack)
        last_narrate = time.time()
        while os.path.exists(VOICE_ON) and time.time() - started < 4 * 3600:
            done = False
            try:
                with open(tp, 'rb') as f:
                    f.seek(offset)
                    chunk = f.read()
            except OSError:
                break
            if chunk:
                buf += chunk
                lines = buf.split(b'\n')
                buf = lines[-1]
                for raw in lines[:-1]:
                    offset += len(raw) + 1
                    for ev in parse_line(raw.decode('utf-8', 'replace')):
                        if ev['type'] == 'final':
                            done = True
                        elif ev['type'] == 'thinking':
                            s = summarize_thinking(ev['text'])
                            if s:
                                last_think = s
                                new_think = True
                        elif ev['type'] == 'tool':
                            last_desc = ev['desc']
            if done:
                break
            now = time.time()
            if now - last_narrate >= INTERVAL and not busy():
                hist = load_history()
                upd = _compose_periodic(last_think, new_think, last_desc, hist)
                if new_think:
                    new_think = False
                if speak_text(prefix + upd):
                    last_narrate = time.time()
            time.sleep(LOOP_SLEEP)
    finally:
        try:
            if open(PIDFILE).read().strip() == str(os.getpid()):
                os.unlink(PIDFILE)
        except Exception:
            pass


def hook_start(stdin_text=None, spawn=True):
    if not os.path.exists(VOICE_ON):
        return None
    data = {}
    try:
        raw = stdin_text if stdin_text is not None else sys.stdin.read()
        if raw.strip():
            data = json.loads(raw)
    except Exception:
        data = {}
    prompt = data.get('prompt') or ''
    tp = data.get('transcript_path')
    sid = data.get('session_id')
    cwd = data.get('cwd')
    prefix = ''
    try:
        prefix = session_prefix(transcript_path=tp, session_id=sid, cwd=cwd) or ''
    except Exception:
        prefix = ''
    hist = load_history()
    ack = pick_ack(prompt, hist)
    spoken = prefix + ack
    # stop previous narrator daemon
    try:
        if os.path.exists(PIDFILE):
            os.kill(int(open(PIDFILE).read().strip()), signal.SIGTERM)
    except Exception:
        pass
    if not spawn:
        return spoken
    if not tp or not os.path.exists(tp):
        # no transcript: just speak the acknowledgement
        try:
            subprocess.Popen([sys.executable, SAY, 'speak', '--text', clean_text(spoken)],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
        except Exception:
            pass
        return spoken
    offset = os.path.getsize(tp)
    ack_b64 = base64.b64encode(ack.encode('utf-8')).decode('ascii')
    pre_b64 = base64.b64encode(prefix.encode('utf-8')).decode('ascii')
    subprocess.Popen([sys.executable, os.path.realpath(__file__), 'run', tp, str(offset), ack_b64, pre_b64],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    return spoken


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'start':
        hook_start()
    elif len(sys.argv) > 2 and sys.argv[1] == 'run':
        try:
            run(sys.argv[2], int(sys.argv[3]),
                sys.argv[4] if len(sys.argv) > 4 else '',
                sys.argv[5] if len(sys.argv) > 5 else '')
        except Exception:
            pass
