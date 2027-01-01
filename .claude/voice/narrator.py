#!/usr/bin/env python3
"""Short, varied spoken acknowledgement when a live-voice prompt arrives (UserPromptSubmit hook)."""
import os, sys, json, random, re

HOME = os.path.expanduser('~')
D = os.environ.get('CLAUDE_VOICE_DIR', f'{HOME}/.local/share/claude-voice')
SAY = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'higgs-tts.py')
VOICE_ON = f'{HOME}/.claude/voice-on'
HISTORY = f'{D}/narrator-phrases.txt'
KEEP_HISTORY = 12

GENERAL = [
    "On it.", "Got it, I'm working on that.", "Okay, let me take a look.", "Sure, I'm on it.",
    "Alright, working on it now.", "Let me handle that for you.", "Okay, I'll get that done.",
    "Got it. Give me a moment.", "Sounds good, I'm on it.", "Okay, let me work through that.",
    "Right away.", "Understood, I'll take a look.", "Sure thing, working on it.",
    "Got it, let me dig in.", "Alright, I'll see what I can do.", "Okay, working on it.",
    "On it, give me a second.", "Got it, I'll take care of that.",
]
QUESTIONS = [
    "Good question, let me check.", "Let me look into that.", "Hmm, let me find out.",
    "Good question, I'll dig into it.", "Let me see what I can find.",
    "Okay, let me check on that for you.", "Interesting question, let me look.",
]
ACTIONS = [
    "Okay, I'll take care of that.", "On it, let me handle that.", "Sure, working on it now.",
    "Got it, I'll get that done.", "Alright, let me fix that up.", "Okay, let me do that now.",
    "On it, I'll update that for you.", "Sure, let me take care of it.", "Alright, doing that now.",
    "Got it, I'll sort that out.", "Okay, let me set that up.", "On it, I'll check that right away.",
    "Sure, I'll get right on that.", "Alright, let me take a closer look.", "Got it, I'll fix that.",
    "Okay, I'm handling that now.",
]
LONG = [
    "Okay, that's a lot. Let me work through it.", "Got all that. I'll work through it step by step.",
    "Okay, big task. I'm on it.", "Got it, let me break that down and work on it.",
    "Alright, I'll work through all of that.", "Okay, let me go through this carefully.",
]
THANKS_GREETING = [
    "Happy to help.", "Anytime!", "You're welcome.", "Glad to help.", "No problem.",
    "Sure thing.", "My pleasure.",
]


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


def pick_phrase(prompt, history=None, rng=None):
    cat = classify(prompt)
    pool = {'long': LONG, 'thanks': THANKS_GREETING, 'question': QUESTIONS,
            'action': ACTIONS, 'general': GENERAL}[cat]
    hist = list(history or [])
    choices = [p for p in pool if p not in hist]
    if not choices:
        choices = list(pool)
    rng = rng or random
    return rng.choice(choices)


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
    hist = load_history()
    phrase = pick_phrase(prompt, hist)
    save_history(hist + [phrase])
    if spawn:
        import subprocess
        subprocess.Popen([sys.executable, SAY, 'speak', '--text', phrase],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    return phrase


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'start':
        hook_start()
