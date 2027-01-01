#!/usr/bin/env python3
"""Live progress narrator: tails the active Claude Code transcript while working and
speaks short progress updates through the live voice (only when ~/.claude/voice-on exists)."""
import os, sys, json, time, glob, signal, subprocess, re

HOME = os.path.expanduser('~')
D = os.environ.get('CLAUDE_VOICE_DIR', f'{HOME}/.local/share/claude-voice')
SAY = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'higgs-tts.py')
VOICE_ON = f'{HOME}/.claude/voice-on'
VOICE_SPEAKING = f'{HOME}/.claude/voice-speaking'
STATE_FILE = f'{D}/state'
INTERVAL = float(os.environ.get('CLAUDE_VOICE_NARRATE_INTERVAL', '20'))
PIDFILE = f'{D}/narrator.pid'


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


def clean_text(t):
    t = re.sub(r'```.*?```', '', t, flags=re.S)
    t = re.sub(r'`([^`]*)`', lambda m: '`' + m.group(1) + '`' if len(m.group(1)) <= 50 else '', t)
    t = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', t)
    t = re.sub(r'[*#>]', ' ', t)
    return re.sub(r'\s+', ' ', t).strip()


def summarize_thinking(text, limit=260):
    """Short spoken version of a thinking block (first sentence(s) up to limit chars)."""
    t = clean_text(text)
    if len(t) <= limit:
        return t
    out = ''
    for sent in re.split(r'(?<=[.!?])\s+', t):
        if out and len(out) + 1 + len(sent) > limit:
            break
        out = (out + ' ' + sent).strip() if out else sent
    if not out:
        out = t[:limit - 1].rstrip() + '…'
    return out


def parse_line(line):
    """Return events from one transcript JSONL line: text / tool / final."""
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
        elif x.get('type') == 'text':
            txt = (x.get('text') or '').strip()
            if len(txt) >= 12:
                events.append({'type': 'text', 'text': txt})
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


def narrate(text, timeout=120):
    text = clean_text(text)
    if len(text) < 4 or busy() or not os.path.exists(VOICE_ON):
        return False
    try:
        subprocess.run([sys.executable, SAY, 'speak', '--text', text],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=timeout)
        return True
    except Exception:
        return False


def run(tp, offset):
    os.makedirs(D, exist_ok=True)
    open(PIDFILE, 'w').write(str(os.getpid()))
    started = time.time()
    first_tool = False
    pending_ack = None
    last_desc = None
    last_narrate = 0.0
    spoken_texts = set()
    buf = b''
    try:
        while os.path.exists(VOICE_ON) and time.time() - started < 4 * 3600:
            try:
                with open(tp, 'rb') as f:
                    f.seek(offset)
                    chunk = f.read()
            except OSError:
                break
            done = False
            if chunk:
                buf += chunk
                lines = buf.split(b'\n')
                buf = lines[-1]
                for raw in lines[:-1]:
                    offset += len(raw) + 1
                    for ev in parse_line(raw.decode('utf-8', 'replace')):
                        if ev['type'] == 'final':
                            done = True
                        elif ev['type'] == 'text':
                            txt = ev['text']
                            key = hash(re.sub(r'\s+', ' ', txt))
                            if key not in spoken_texts and narrate(txt):
                                spoken_texts.add(key)
                                last_narrate = time.time()
                        elif ev['type'] == 'thinking':
                            summary = summarize_thinking(ev['text'])
                            key = hash('think:' + re.sub(r'\s+', ' ', summary))
                            if key not in spoken_texts and narrate(f"I'm thinking: {summary}"):
                                spoken_texts.add(key)
                                last_narrate = time.time()
                                first_tool = True   # thinking already served as the immediate update
                        elif ev['type'] == 'tool':
                            last_desc = ev['desc']
                            if not first_tool:
                                first_tool = True
                                pending_ack = f"Okay, I'm on it. {last_desc} I'll continue working and keep you posted."
                                if narrate(pending_ack):
                                    pending_ack = None
                                    last_narrate = time.time()
                if done:
                    break
            now = time.time()
            if pending_ack and now - last_narrate >= 0.1 and narrate(pending_ack):
                pending_ack = None
                last_narrate = now
            elif last_desc and not pending_ack and now - last_narrate >= INTERVAL:
                if narrate(f"Still working. {last_desc} I'll keep going."):
                    last_narrate = now
            time.sleep(0.5)
    finally:
        try:
            if open(PIDFILE).read().strip() == str(os.getpid()):
                os.unlink(PIDFILE)
        except Exception:
            pass


def hook_start():
    if not os.path.exists(VOICE_ON):
        return
    data = {}
    try:
        raw = sys.stdin.read()
        if raw.strip():
            data = json.loads(raw)
    except Exception:
        data = {}
    tp = data.get('transcript_path')
    if not tp or not os.path.exists(tp):
        files = [f for f in glob.glob(f'{HOME}/.claude/projects/*/*.jsonl') if '/subagents/' not in f]
        tp = max(files, key=os.path.getmtime) if files else None
    if not tp:
        return
    try:
        if os.path.exists(PIDFILE):
            os.kill(int(open(PIDFILE).read().strip()), signal.SIGTERM)
    except Exception:
        pass
    offset = os.path.getsize(tp)
    subprocess.Popen([sys.executable, os.path.realpath(__file__), 'run', tp, str(offset)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)


if __name__ == '__main__':
    mode = sys.argv[1] if len(sys.argv) > 1 else ''
    if mode == 'start':
        hook_start()
    elif mode == 'run' and len(sys.argv) >= 4:
        try:
            run(sys.argv[2], int(sys.argv[3]))
        except Exception:
            pass
