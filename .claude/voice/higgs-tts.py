#!/usr/bin/env python3
"""Higgs v3 (Monika clone) TTS for Claude voice loop + WhatsApp call.

Modes:
  speak [--text TEXT | --text-file FILE]   stream PCM to paplay (live loop voice)
  synth --text TEXT --out FILE [--mp3]     render to wav/mp3 file
  ensure-server                            start persistent higgs_server if needed
  wa-call --voice X --text T --write-media F   edge-tts/claude wrapper for wa-mcp
"""
import os, sys, socket, struct, subprocess, time, threading, queue, re, wave, array, tempfile, fcntl, argparse, urllib.parse, signal

HOME = os.path.expanduser('~')
D = os.environ.get('CLAUDE_VOICE_DIR', f'{HOME}/.local/share/claude-voice')
HDIR = os.environ.get('CLAUDE_VOICE_HIGGS_DIR', f'{HOME}/tts-higgs')
SERVER = os.environ.get('CLAUDE_VOICE_HIGGS_SERVER', f'{HDIR}/HiggsTTS.cpp/build-cu/bin/higgs_server')
MODEL = os.environ.get('CLAUDE_VOICE_HIGGS_MODEL', f'{HDIR}/gguf/higgs-v3-tts-v2.gguf')
TOKENIZER = f'{HDIR}/gguf/higgs_tts_v3_tokenizer.json'
REF = os.environ.get('CLAUDE_VOICE_REF', os.path.join(os.path.dirname(os.path.realpath(__file__)), 'refs', 'monika_ref_clean.wav'))
REF_TEXT = os.environ.get('CLAUDE_VOICE_REF_TEXT',
    'देश भर में सिर्फ एक हफते में दो करोड बोटल बिकी। वजह पूछिये किसी से भी जिसने इस्तिमाल किया। फ्रेश लाइन अब हर घर की जरूरत है।')
PORT = int(os.environ.get('CLAUDE_VOICE_HIGGS_PORT', '9989'))
TEMP = float(os.environ.get('CLAUDE_VOICE_HIGGS_TEMP', '0.85'))
SINK = os.environ.get('CLAUDE_VOICE_SINK', 'claude_ec_sink')
MAX_CHARS = int(os.environ.get('CLAUDE_VOICE_CHUNK_CHARS', '350'))
SR = 24000
IDLE = int(os.environ.get('CLAUDE_VOICE_HIGGS_IDLE', '180'))          # seconds idle before freeing GPU
MIN_FREE_MB = int(os.environ.get('CLAUDE_VOICE_HIGGS_MIN_FREE_MB', '5000'))
MOOD = os.environ.get('CLAUDE_VOICE_MOOD', 'auto')                    # auto | off
LAST_USE = f'{D}/higgs-last-use'
PROMPT_START = f'{D}/prompt-start'
REQUEST_LOCK = f'{D}/higgs-request.lock'
HIGGS_TIMEOUT = float(os.environ.get('CLAUDE_VOICE_HIGGS_TIMEOUT', '45'))
VOICE_ON = f'{HOME}/.claude/voice-on'
SERVER_PATTERN = 'HiggsTTS.cpp/build-cu/bin/higgs_server --model'


def port_open():
    try:
        s = socket.create_connection(('127.0.0.1', PORT), timeout=0.25)
        s.close()
        return True
    except OSError:
        return False


def touch_last_use():
    try:
        os.makedirs(D, exist_ok=True)
        open(LAST_USE, 'w').write(str(int(time.time())))
    except Exception:
        pass


def free_vram_mb():
    try:
        out = subprocess.check_output(['nvidia-smi', '--query-gpu=memory.free',
                                       '--format=csv,noheader,nounits'], text=True, timeout=3)
        return int(float(out.strip().splitlines()[0]))
    except Exception:
        return None


def start_watcher():
    """One detached watchdog that kills the model server after IDLE seconds without use."""
    try:
        pidf = f'{D}/higgs-watch.pid'
        if os.path.exists(pidf):
            try:
                os.kill(int(open(pidf).read().strip()), 0)
                return
            except Exception:
                pass
        subprocess.Popen([sys.executable, os.path.abspath(__file__), 'watchdog'],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except Exception:
        pass


def watchdog():
    pidf = f'{D}/higgs-watch.pid'
    open(pidf, 'w').write(str(os.getpid()))
    interval = min(max(2, IDLE // 3), 30)
    try:
        while True:
            time.sleep(interval)
            if not port_open():
                break
            try:
                last = float(open(LAST_USE).read().strip())
            except Exception:
                last = 0
            if time.time() - last >= IDLE:
                subprocess.run(['pkill', '-f', SERVER_PATTERN],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                break
    finally:
        try:
            if open(pidf).read().strip() == str(os.getpid()):
                os.unlink(pidf)
        except Exception:
            pass


def ensure_server():
    touch_last_use()
    if port_open():
        return
    os.makedirs(D, exist_ok=True)
    with open(f'{D}/higgs-server.lock', 'w') as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        if port_open():
            return
        free = free_vram_mb()
        if free is not None and free < MIN_FREE_MB:
            raise RuntimeError(f'not enough free VRAM ({free} MiB < {MIN_FREE_MB} MiB)')
        log = open(f'{D}/higgs-server.log', 'ab')
        cmd = [SERVER, '--model', MODEL, '--ref-wav', REF, '--ref-text', REF_TEXT,
               '--tokenizer', TOKENIZER, '--port', str(PORT), '--stream',
               '--temperature', str(TEMP), '--seed', '42']
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                start_new_session=True, close_fds=True)
        open(f'{D}/higgs-server.pid', 'w').write(str(proc.pid))
        for _ in range(200):
            if port_open():
                return
            time.sleep(0.05)
        raise RuntimeError(f'higgs_server did not start (see {D}/higgs-server.log)')


def unload_server():
    """Stop the Higgs server and wait for the port to close (frees GPU VRAM)."""
    os.makedirs(D, exist_ok=True)
    with open(f'{D}/higgs-server.lock', 'w') as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        for sig in (None, '-9'):
            cmd = ['pkill'] + ([sig] if sig else []) + ['-f', SERVER_PATTERN]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(40):
                if not port_open():
                    return
                time.sleep(0.05)


def cleanup_if_not_live():
    """Live conversation off: one-shot synth (WhatsApp call, PTT) unloads the model."""
    if os.path.exists(VOICE_ON):
        return
    try:
        os.makedirs(D, exist_ok=True)
        with open(REQUEST_LOCK, 'w') as lockf:
            try:
                fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return  # another request is active or queued; it will clean up
            try:
                if not os.path.exists(VOICE_ON) and port_open():
                    unload_server()
            finally:
                fcntl.flock(lockf, fcntl.LOCK_UN)
    except Exception:
        pass


PAUSE_TAG = {'slow': '<|prosody:long_pause|>', 'neutral': '<|prosody:pause|>', 'energetic': '<|prosody:pause|>'}
CHUNK_GAP = {'slow': 0.65, 'neutral': 0.40, 'energetic': 0.20}


ABBREVIATIONS = [
    (r'(?i)(?<![A-Za-z])e\.g\.?,?', 'for example,'),
    (r'(?i)(?<![A-Za-z])i\.e\.?,?', 'that is,'),
    (r'(?i)(?<![A-Za-z])etc\.?(?![A-Za-z])', 'etcetera'),
    (r'(?i)(?<![A-Za-z])vs\.?(?![A-Za-z])', 'versus'),
    (r'(?i)(?<![A-Za-z])a\.?k\.?a\.?(?![A-Za-z])', 'also known as'),
    (r'(?i)(?<![A-Za-z])approx\.?(?![A-Za-z])', 'approximately'),
    (r'(?<![A-Za-z])ASAP(?![A-Za-z])', 'as soon as possible'),
    (r'(?<![A-Za-z])FYI(?![A-Za-z])', 'for your information'),
    (r'(?<![A-Za-z])BTW(?![A-Za-z])', 'by the way'),
    (r'(?<![A-Za-z])IMO(?![A-Za-z])', 'in my opinion'),
    (r'(?<![A-Za-z])tldr(?![A-Za-z])', 'too long did not read'),
    (r'(?<![A-Za-z])wrt(?![A-Za-z])', 'with respect to'),
    (r'\s&\s', ' and '),
    (r'\bw/', 'with '),
]

PATH_RE = re.compile(r'(?<![\w:/.])~?(?:/(?:\.?[\w@+-]+(?:\.[\w@+-]+)*))+/ ?'.replace(' ?','?'))
FILENAME_RE = re.compile(r'(?<![\w/.])([A-Za-z0-9_+-]+(?:\.[A-Za-z0-9_+-]+)+)(?![\w/.])')
VAR_RE = re.compile(r'\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?')


def _say_path_component(c):
    c = c.replace('_', ' ').replace('-', ' ')
    if c.startswith('.') and len(c) > 1:
        return 'dot ' + c[1:].replace('.', ' dot ')
    return c.replace('.', ' dot ')


def _say_path(m):
    p = m.group(0)
    home_user = os.path.basename(os.path.expanduser('~'))
    if p.startswith('~/'):
        # ~/Downloads -> home slash Downloads (never "tilde" for Linux paths)
        out = ['home', 'slash']
        comps = [c for c in p[2:].split('/') if c]
    elif p.startswith('/'):
        comps = [c for c in p[1:].split('/') if c]
        if comps and comps[0] == 'home' and len(comps) >= 2 and comps[1] == home_user:
            out = ['home', 'slash']
            comps = comps[2:]
        else:
            out = ['slash']
    else:
        out = []
        comps = [c for c in p.split('/') if c]
    for i, c in enumerate(comps):
        if i > 0:
            out.append('slash')
        out.append(_say_path_component(c))
    return ' '.join(w for w in out if w).strip()


def _say_filename(m):
    tok = m.group(1)
    # leave decimal numbers and decimal+unit values (3.14, 2.4GHz) for the unit expander
    if not re.search(r'[A-Za-z]', tok) or re.match(r'^\d+(?:\.\d+)+[A-Za-z]', tok):
        return tok
    return ' dot '.join(part.replace('-', ' ').replace('_', ' ') for part in tok.split('.'))


def _say_flag_long(m):
    name = m.group(1).replace('_', ' ').replace('-', ' ')
    return 'dash dash ' + name


def _say_flag_short(m):
    body = m.group(1)
    if body.isalpha() and len(body) <= 5:
        return 'dash ' + ' '.join(body)
    return 'dash ' + body.replace('-', ' ')


def _shell_ops(s):
    s = re.sub(r'2>&1', ' redirect stderr to stdout ', s)
    s = re.sub(r'2>\s*/dev/null', ' redirect errors to dev null ', s)
    s = s.replace('&&', ' and then ')
    s = s.replace('||', ' or ')
    s = s.replace('>>', ' append to ')
    s = s.replace('|', ' pipe ')
    s = s.replace('>', ' redirect to ')
    s = s.replace('<', ' read from ')
    return s


def _paths_and_files(s):
    s = re.sub(r'(?<![\w])\.\./', 'dot dot slash ', s)
    s = re.sub(r'(?<![\w])\./', 'dot slash ', s)
    s = PATH_RE.sub(_say_path, s)
    s = re.sub(r'(?<![\w])~(?![\w/])', 'tilde', s)
    s = FILENAME_RE.sub(_say_filename, s)
    return s


def _flags(s):
    s = re.sub(r'(?<![\w-])--([A-Za-z0-9][A-Za-z0-9_-]*)', _say_flag_long, s)
    s = re.sub(r'(?<![\w-])-([A-Za-z][A-Za-z0-9-]{0,4})(?![\w-])', _say_flag_short, s)
    s = re.sub(r'(?<![\w])\+([A-Za-z][A-Za-z0-9]{0,3})(?![\w])', lambda m: 'plus ' + ' '.join(m.group(1)), s)
    return s


def _vars_common(s):
    s = VAR_RE.sub(lambda m: 'dollar ' + m.group(1).replace('_', ' '), s)
    s = re.sub(r'_+', ' ', s)
    s = re.sub(r'(?<=[\w)])=(?=[\w(])', ' equals ', s)
    return s


def _normalize_code_span(code):
    s = _shell_ops(code)
    s = _paths_and_files(s)
    s = _flags(s)
    s = _vars_common(s)
    return s


def _normalize_prose(text):
    s = text
    for pat, rep in ABBREVIATIONS:
        s = re.sub(pat, rep, s)
    s = _paths_and_files(s)
    s = _vars_common(s)
    return s


_NUM = r'(\d[\d,]*(?:\.\d+)?)'
_DECADES = {
    '00': 'hundreds', '10': 'tens', '20': 'twenties', '30': 'thirties', '40': 'forties',
    '50': 'fifties', '60': 'sixties', '70': 'seventies', '80': 'eighties', '90': 'nineties',
}
_TIME_CUE = re.compile(r'\b(took|takes?|take|wait\w*|after|before|within|duration|timeout\w*|sleep\w*|slept|elapsed|every|per|interval|minute\w*|hour\w*|second\w*|delay\w*|later|earlier|since|until|for|nap|break|pause|meeting|call|video|movie|session|period|timer?|deadline)\b', re.I)
_DIST_CUE = re.compile(r'\b(long|wide|high|tall|deep|distance|length|width|height|depth|radius|diameter|altitude|elevation|away|apart|far|thick|thin|narrow|from|above|below|beyond|cable|rope|wire|hose|pole|post|wall|room|road|street|bridge|tunnel|pipe|tree|ladder|tower|building|ceiling|floor|meter\w*|metre\w*|kilometer\w*|centimeter\w*|millimeter\w*|feet|foot|miles?|yard\w*)\b', re.I)
_MONEY_CUE = re.compile(r'\b(dollars?|usd|eur|euros?|rupees?|yen|gbp|inr|jpy|million|billion|valuation|revenue|profit|funding|worth|market\s+cap|cost|price|salary|budget|investment|funding\s+round)\b', re.I)
_CLAUSE_SEP = re.compile(r'[.!?;,\n]|\b(?:and|then|but)\b', re.I)
_MASS_CTX = re.compile(r'\b(weigh\w*|mass|sugar|flour|salt|protein|fat|dose|powder|ingredient\w*|grams?)\b', re.I)
_CURRENCY = {'$': 'dollars', '€': 'euros', '£': 'pounds', '₹': 'rupees', '¥': 'yen'}


def _plural(num, singular, plural):
    try:
        one = float(num.replace(',', '')) == 1.0
    except ValueError:
        one = False
    return singular if one else plural


def _say_4digit_decade(yyyy):
    year = int(yyyy)
    base = {1900: 'nineteen hundreds', 2000: 'two thousands'}
    if year in base:
        return base[year]
    pref = 'nineteen ' if year < 2000 else 'twenty '
    return pref + _DECADES.get(f'{year % 100:02d}', '')


def _local_clause(s, start, end):
    cstart = 0
    for mm in _CLAUSE_SEP.finditer(s, 0, start):
        cstart = mm.end()
    nxt = _CLAUSE_SEP.search(s, end)
    cend = nxt.start() if nxt else len(s)
    return s[cstart:cend], cstart


def _nearest_gap(regex, clause, rel_start, rel_end):
    best = None
    for mm in regex.finditer(clause):
        if mm.end() <= rel_start:
            gap = rel_start - mm.end()
        elif mm.start() >= rel_end:
            gap = mm.start() - rel_end
        else:
            gap = 0
        best = gap if best is None else min(best, gap)
    return best


def _m_ctx(m):
    """Resolve number+m using local clause cues: minutes / meters / million; leave if not clear."""
    num = m.group(1)
    txt = m.string
    clause, cstart = _local_clause(txt, m.start(), m.end())
    rs, re_ = m.start() - cstart, m.end() - cstart
    cands = []
    for name, rx in (('time', _TIME_CUE), ('dist', _DIST_CUE), ('money', _MONEY_CUE)):
        gap = _nearest_gap(rx, clause, rs, re_)
        if gap is not None:
            cands.append((gap, name))
    if not cands:
        return m.group(0)
    cands.sort()
    if len(cands) > 1 and cands[0][0] + 6 > cands[1][0]:
        return m.group(0)   # competing cues too close -> ambiguous, leave alone
    kind = cands[0][1]
    if kind == 'money':
        return f"{num} million"
    if kind == 'time':
        return f"{num} {_plural(num, 'minute', 'minutes')}"
    return f"{num} {_plural(num, 'meter', 'meters')}"


def _g_ctx(m):
    num = m.group(1)
    txt = m.string
    ctx = txt[max(0, m.start() - 55):min(len(txt), m.end() + 55)]
    if _MASS_CTX.search(ctx):
        return f"{num} {_plural(num, 'gram', 'grams')}"
    return m.group(0)


def expand_units(s):
    """Speak unit abbreviations in context: 10s -> 10 seconds, 100ms -> 100 milliseconds, etc.
    Ambiguous single-letter units (m = minutes/meters, g = grams/5G) are only expanded when
    surrounding context clearly picks one meaning; otherwise left untouched."""
    # decades first (1990s, the 90s) so they don't become seconds
    s = re.sub(r'\b(19\d0|20\d0)s\b', lambda m: _say_4digit_decade(int(m.group(1))) if m.group(1).endswith('0') else m.group(0), s)
    s = re.sub(r'\b(the|in|from|since|early|late|mid)\s+([2-9]0)s\b',
               lambda m: f"{m.group(1)} {_DECADES.get(m.group(2), m.group(2))}", s, flags=re.I)
    # explicit multi-char / unambiguous units
    rules = [
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(ms|msecs?|milliseconds?)\b', 'millisecond', 'milliseconds'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(us|µs|μs|microseconds?)\b', 'microsecond', 'microseconds'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(ns|nanoseconds?)\b', 'nanosecond', 'nanoseconds'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(secs?|seconds?)\b', 'second', 'seconds'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*s\b', 'second', 'seconds'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(mins?|minutes?)\b', 'minute', 'minutes'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(hrs?|hours?)\b', 'hour', 'hours'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*h\b', 'hour', 'hours'),
        # data rates before sizes
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(kbps|mbps|gbps|tbps)\b', None, None),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(kib|mib|gib|tib)\b', None, None),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(kb|mb|gb|tb)\b', None, None),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(k|m|g|t)hz\b', None, None),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*hz\b', 'hertz', 'hertz'),
        # power (W is unambiguous after a number; 33.6 W -> 33.6 watts)
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(w|watts?)\b', 'watt', 'watts'),
        # distance / mass / volume
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(km)\b', 'kilometer', 'kilometers'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(cm)\b', 'centimeter', 'centimeters'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(mm)\b', 'millimeter', 'millimeters'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(mi|miles?)\b', 'mile', 'miles'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(ft|feet)\b', 'foot', 'feet'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(kg|kilograms?|kilos?)\b', 'kilogram', 'kilograms'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(mg|milligrams?)\b', 'milligram', 'milligrams'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(lbs?|pounds?)\b', 'pound', 'pounds'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(oz|ounces?)\b', 'ounce', 'ounces'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(ml|milliliters?)\b', 'milliliter', 'milliliters'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(?-i:L)\b', 'liter', 'liters'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*°\s*C\b', 'degree Celsius', 'degrees Celsius'),
        (r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*°\s*F\b', 'degree Fahrenheit', 'degrees Fahrenheit'),
    ]
    # handle data-rate / size / frequency with custom word forms
    def repl_unit(unit_map):
        def f(m):
            num, u = m.group(1), m.group(2).lower()
            sing, plur = unit_map[u]
            return f"{num} {_plural(num, sing, plur)}"
        return f
    s = re.sub(r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(kbps|mbps|gbps|tbps)\b',
               repl_unit({'kbps': ('kilobit per second', 'kilobits per second'),
                          'mbps': ('megabit per second', 'megabits per second'),
                          'gbps': ('gigabit per second', 'gigabits per second'),
                          'tbps': ('terabit per second', 'terabits per second')}), s, flags=re.I)
    s = re.sub(r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(kib|mib|gib|tib)\b',
               repl_unit({'kib': ('kibibyte', 'kibibytes'), 'mib': ('mebibyte', 'mebibytes'),
                          'gib': ('gibibyte', 'gibibytes'), 'tib': ('tebibyte', 'tebibytes')}), s, flags=re.I)
    s = re.sub(r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(kb|mb|gb|tb)\b',
               repl_unit({'kb': ('kilobyte', 'kilobytes'), 'mb': ('megabyte', 'megabytes'),
                          'gb': ('gigabyte', 'gigabytes'), 'tb': ('terabyte', 'terabytes')}), s, flags=re.I)
    s = re.sub(r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*([kmgt]hz)\b',
               repl_unit({'khz': ('kilohertz', 'kilohertz'), 'mhz': ('megahertz', 'megahertz'),
                          'ghz': ('gigahertz', 'gigahertz'), 'thz': ('terahertz', 'terahertz')}), s, flags=re.I)
    s = re.sub(r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(kw|kilowatts?)\b',
               repl_unit({'kw': ('kilowatt', 'kilowatts')}), s, flags=re.I)
    s = re.sub(r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(mw|megawatts?)\b',
               repl_unit({'mw': ('megawatt', 'megawatts')}), s, flags=re.I)
    s = re.sub(r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*(gw|gigawatts?)\b',
               repl_unit({'gw': ('gigawatt', 'gigawatts')}), s, flags=re.I)
    for pat, sing, plur in rules:
        if sing is None:
            continue
        s = re.sub(pat, lambda m: f"{m.group(1)} {_plural(m.group(1), sing, plur)}", s, flags=re.I)
    # $10m / €5m -> money (before generic m)
    s = re.sub(r'([$€£₹¥])\s*(\d[\d,]*(?:\.\d+)?)\s*[mM]\b', lambda m: f"{m.group(2)} million {_CURRENCY.get(m.group(1), '')}".strip(), s)
    # ambiguous single-letter units: resolve only with clear context
    s = re.sub(r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*m\b(?![A-Za-z0-9_/])', _m_ctx, s)
    s = re.sub(r'(?<![A-Za-z0-9_.])' + _NUM + r'\s*g\b', _g_ctx, s)
    # percent
    s = re.sub(r'(\d)\s*%', r'\1 percent', s)
    return s


def normalize_text(text):
    """Normalize speech text. Shell operators/flags are converted ONLY inside `backticks` (command spans)."""
    if not text:
        return text
    s = text
    saved = []
    def _save(m):
        saved.append(m.group(0))
        return f'\x00K{len(saved)-1}\x00'
    s = re.sub(r'https?://[^\s)\]}>]+', _save, s)
    s = re.sub(r'<\|[^|>]+\|>', _save, s)
    # inline code spans: treat as shell commands (short spans only survive tts.sh's 50-char filter)
    s = re.sub(r'`([^`]*)`', lambda m: ' ' + _normalize_code_span(m.group(1)) + ' ', s)
    # everything else is prose: no pipe/redirect/flag expansion
    s = _normalize_prose(s)
    # units / measurements in context (10s -> 10 seconds, 100ms -> 100 milliseconds, ...)
    s = expand_units(s)
    # tidy punctuation artifacts
    s = re.sub(r',\s*,+', ',', s)
    s = re.sub(r'[ \t]{2,}', ' ', s)
    for i, u in enumerate(saved):
        s = s.replace(f'\x00K{i}\x00', u)
    return s.strip()


def split_text(text, max_chars=MAX_CHARS, pace='neutral'):
    text = re.sub(r'\s+', ' ', text).strip()
    if not text:
        return []
    parts = re.split(r'(?<=[.!?…])\s+', text)
    chunks, cur = [], ''
    last_len = 0
    for p in parts:
        if not p:
            continue
        if cur:
            long_one = max(last_len, len(p)) >= (70 if pace == 'energetic' else 45)
            if pace == 'slow' and long_one:
                sep = ' <|prosody:long_pause|> '
            elif long_one:
                sep = ' <|prosody:pause|> '
            else:
                sep = ' '
        else:
            sep = ''
        if cur and len(cur) + len(sep) + len(p) > max_chars:
            chunks.append(cur); cur = p
        else:
            cur = (cur + sep + p).strip()
        last_len = len(p)
        # hard-split overlong single sentences at spaces, avoiding tag boundaries
        while len(cur) > max_chars:
            cut = cur.rfind(' ', 0, max_chars)
            if cut <= 0:
                cut = max_chars
            while 0 < cut < len(cur):
                lt = cur.rfind('<|', 0, cut)
                gt = cur.rfind('|>', 0, cut)
                if lt > gt:
                    nxt = cur.find('|>', cut)
                    cut = nxt + 2 if nxt > 0 else len(cur)
                else:
                    break
            chunks.append(cur[:cut].strip()); cur = cur[cut:].strip(); last_len = len(cur)
    if cur:
        chunks.append(cur)
    return [c for c in chunks if c]


def mood_pace(tag):
    if not tag:
        return 'neutral'
    if 'speed_slow' in tag or any(x in tag for x in ('emotion:shame', 'emotion:sadness',
            'emotion:contemplation', 'emotion:helplessness', 'emotion:longing', 'emotion:affection')):
        return 'slow'
    if 'expressive_high' in tag or any(x in tag for x in ('emotion:elation', 'emotion:enthusiasm',
            'emotion:amusement', 'emotion:determination', 'emotion:anger', 'emotion:pride')):
        return 'energetic'
    return 'neutral'


def silence_bytes(seconds):
    return b'\x00\x00\x00\x00' * int(SR * seconds)


MOOD_TAGS = {
    'affection': '<|emotion:affection|>',
    'amusement': '<|emotion:amusement|>',
    'anger': '<|emotion:anger|>',
    'contemplation': '<|emotion:contemplation|>',
    'contentment': '<|emotion:contentment|>',
    'determination': '<|emotion:determination|>',
    'elation': '<|emotion:elation|><|prosody:expressive_high|>',
    'enthusiasm': '<|emotion:enthusiasm|>',
    'fear': '<|emotion:fear|>',
    'pride': '<|emotion:pride|>',
    'relief': '<|emotion:relief|>',
    'sadness': '<|emotion:sadness|><|prosody:speed_slow|>',
    'shame': '<|emotion:shame|><|prosody:speed_slow|>',
    'surprise': '<|emotion:surprise|>',
    'confusion': '<|emotion:confusion|>',
    'longing': '<|emotion:longing|><|prosody:speed_slow|>',
}

MOOD_LEXICON = {
    'elation': ['awesome', 'amazing', 'celebrate', 'celebration', 'congrats', 'congratulations', 'woohoo', 'yay', 'perfect', 'wonderful', 'happy', 'joy'],
    'enthusiasm': ['excited', 'exciting', 'ready to go', "let's go", 'cannot wait', "can't wait", 'great news'],
    'pride': ['done', 'completed', 'complete', 'finished', 'fixed', 'works', 'working', 'success', 'successful', 'passed', 'all set', 'built', 'created', 'ready'],
    'relief': ['phew', 'finally', 'thank goodness', 'at last', 'over', 'fixed it', 'got it working'],
    'shame': ['sorry', 'apologize', 'apologies', 'apology', 'my bad', 'my fault', 'oops'],
    'sadness': ['sad', 'sadly', 'miss', 'unfortunately', 'regret', 'crying', 'cry', 'tears', 'feels bad'],
    'fear': ['scary', 'scared', 'afraid', 'worried', 'terrified', 'panic'],
    'anger': ['angry', 'mad', 'furious', 'unacceptable', 'not fair', 'annoying', 'hate'],
    'amusement': ['haha', 'hehe', 'lol', 'funny', 'joke', 'joking', 'hilarious', 'laugh', 'laughing'],
    'surprise': ['wow', 'whoa', 'surprise', 'surprised', 'unbelievable', "can't believe", 'come on', 'wait what', 'no way'],
    'determination': ['careful', 'warning', 'warn', 'important', 'urgent', 'never', 'must', 'make sure', 'stop', 'critical', 'danger', 'dangerous', 'attention', 'heads up'],
    'contemplation': ['think', 'thinking', 'maybe', 'perhaps', 'explain', 'consider', 'understand', 'reason', 'likely', 'probably', 'question'],
    'affection': ['love', 'sweetheart', 'dear', 'buddy', 'friend', 'warm', 'welcome', 'glad', 'happy to help'],
    'confusion': ['confusing', 'confused', 'not sure', 'unclear', 'what do you mean', "don't understand"],
    'longing': ['miss you', 'longing', 'wish i could', 'waiting for'],
}


KITTY_MARKER = os.path.expanduser('~/.config/kitty/auto_marker.py')

def load_kitty_patterns():
    try:
        ns = {}
        exec(open(KITTY_MARKER, encoding='utf-8').read(), ns)
        E, S, T = ns['E'], ns['S'], ns['T']
        wrap = lambda pat: re.compile(r'(?<![A-Za-z0-9])(?:' + pat + r')(?![A-Za-z0-9])', re.I)
        return wrap(E), wrap(S), wrap(T)
    except Exception:
        rx = lambda words: re.compile(r'(?<![A-Za-z0-9])(?:' + '|'.join(words) + r')(?![A-Za-z0-9])', re.I)
        return (rx(['error', 'errors', 'failed', 'fail', 'failure', 'cannot', 'broken', 'wrong', 'warning']),
                rx(['done', 'fixed', 'success', 'working', 'complete', 'completed', 'passed', 'ready']),
                rx(['loading', 'pending', 'processing', 'important', 'should', 'must', 'status']))

RE_KITTY_E, RE_KITTY_S, RE_KITTY_T = load_kitty_patterns()

EMOJI_SCORES = {
    'elation': '🎉🥳🎊🎂🍾🎈🏆✨🌟⭐💫🥂😄😁😃😊🙂😋',
    'affection': '❤💕💖💗💓💞😍🥰😘🤗😻',
    'amusement': '😂🤣😆😹😜😝🤪😉😏',
    'sadness': '😢😭😿💔😔😞🥲😥😓',
    'anger': '😡😠🤬💢👿',
    'surprise': '😮😲😯🤯🙀',
    'fear': '😱😨😰😖😣',
    'determination': '💪😤🫡',
    'contemplation': '🤔🤨🧐😕😵💫🙃',
}
WARN_EMOJI = '⚠🚨⛔❗‼⁉'
OK_EMOJI = '✅✔👍👌'
CRY_EMOJI = '😭😢😿🥲'

RE_WARN = re.compile(r'\b(warning|warn|alert|alarm|danger|dangerous|hazard|caution|urgent|critical|important|attention|careful|emergency|risk)\b', re.I)
RE_APOLOGY = re.compile(r'\b(sorry|apolog\w*|oops|my bad|my fault|pardon)\b', re.I)
RE_SAD = re.compile(r'\b(sad|sadly|miss|unfortunately|regret|crying|cry|tears|heartbroken|unhappy)\b', re.I)
RE_STRONG_POS = re.compile(r'\b(awesome|amazing|congrat\w*|celebrat\w*|woohoo|yay|perfect|wonderful|excited|exciting|great news|thrilled|delighted|fantastic|brilliant)\b', re.I)
RE_STRONG_OK = re.compile(r'(done|complete|completed|fixed|success\w*|succeed\w*|passed|passing|works|working|built|created|finished|ready|all set|resolved|deployed|installed|configured|saved|verified|confirmed|healthy|online|running|ok|okay)', re.I)
RE_STRONG_STATUS = re.compile(r'(loading|pending|processing|waiting|building|testing|running|starting|stopping|restarting|downloading|uploading|installing|configuring|checking|scanning|analyzing|working on|in progress|important|must|should|required|necessary|essential|todo)', re.I)
RE_IMPORTANT = re.compile(r'\b(important|must|should|required|mandatory|essential|urgent|critical|never|always)\b', re.I)
RE_FAIL = re.compile(r'(error\w*|fail\w*|broken|crash\w*|exception|traceback|denied|refused|unavailable|unreachable|invalid|corrupt\w*|wrong|cannot|can.t|could not|unable|timeout\w*|fatal|panic|abort\w*|stuck|bug|issue|problem|econn\w+|etimedout|epipe|eaddrinuse|enoent|exit code)', re.I)


def choose_mood(text):
    """Score emojis + kitty terminal-color keyword sets (E/S/T) + task duration -> (emotion, tag, pace)."""
    low = text.lower()
    elapsed = 0
    try:
        elapsed = time.time() - os.path.getmtime(PROMPT_START)
        if elapsed < 0 or elapsed > 4 * 3600:
            elapsed = 0
    except Exception:
        elapsed = 0
    scores = {}

    def add(emo, w):
        scores[emo] = scores.get(emo, 0.0) + w

    # 1) emojis are explicit signals
    for emo, chars in EMOJI_SCORES.items():
        n = sum(text.count(c) for c in chars)
        if n:
            add(emo, min(n, 3) * 2.5)
    if any(c in text for c in '🎉🥳🎊🎂🍾🎈🥂'):
        add('elation', 3.5)
    if any(c in text for c in WARN_EMOJI):
        add('determination', 2.5)
    if any(c in text for c in OK_EMOJI):
        add('pride', 1.5)

    # 2) kitty keyword colour classes: E=errors(red), S=success(green), T=status/in-progress(yellow)
    #    Keep only meaningful matches for prose (ignore generic words like "up", "not", "task").
    e_hits = [m.group(0) for m in RE_KITTY_E.finditer(text)]
    s_hits = [m.group(0) for m in RE_KITTY_S.finditer(text)]
    t_hits = [m.group(0) for m in RE_KITTY_T.finditer(text)]
    e_strong = e_hits and (RE_FAIL.search(text) or RE_WARN.search(text) or RE_APOLOGY.search(text) or RE_SAD.search(text))
    s_strong = [h for h in s_hits if RE_STRONG_OK.fullmatch(h)] or (s_hits and RE_STRONG_POS.search(text))
    t_strong = [h for h in t_hits if RE_STRONG_STATUS.fullmatch(h)]
    if e_strong:
        w = min(len(e_hits), 4)
        if RE_WARN.search(text):
            add('determination', 1.5 + 0.4 * w)
        if RE_APOLOGY.search(text):
            add('shame', 2.0)
        if RE_SAD.search(text):
            add('sadness', 1.8)
        if RE_FAIL.search(text) and not (RE_WARN.search(text) or RE_APOLOGY.search(text) or RE_SAD.search(text)):
            add('contemplation', 1.6)
    if s_strong:
        w = min(len(s_hits), 4)
        if RE_STRONG_POS.search(text):
            add('elation', 1.5 + 0.5 * w)
        else:
            add('pride', 1.0 + 0.35 * w)
        add('contentment', 0.3)
    if t_strong:
        w = min(len(t_strong), 4)
        if RE_IMPORTANT.search(text):
            add('determination', 0.9 + 0.25 * w)
        else:
            add('contemplation', 0.7 + 0.15 * w)

    # 3) fallback emotion lexicon (covers words kitty doesn't highlight, e.g. excited/love/joke)
    for emo, words in MOOD_LEXICON.items():
        for wd in words:
            n = len(re.findall(r'(?<![a-z])' + re.escape(wd) + r'(?![a-z])', low))
            if n:
                add(emo, min(n, 3) * 0.5)

    # 4) punctuation / caps / emoji extras
    if '!' in text:
        add('elation', 0.35); add('enthusiasm', 0.35)
    if '?' in text:
        add('contemplation', 0.35)
    if text.strip().endswith('?'):
        add('contemplation', 0.7)
    if any(len(w) > 3 and w.isupper() for w in text.split()):
        add('determination', 0.7)
    if any(c in text for c in CRY_EMOJI):
        add('sadness', 1.0)

    # 5) task-duration context
    positive = bool(s_hits) or scores.get('pride', 0) > 0 or scores.get('elation', 0) > 0
    negative = bool(e_hits) and (scores.get('shame', 0) > 0 or scores.get('contemplation', 0) > 0 or scores.get('determination', 0) > 0)
    if elapsed > 15 * 60:
        if positive and not negative:
            add('pride', 2.5); add('relief', 1.0); add('elation', 0.8)
        else:
            add('pride', 0.4)
    elif elapsed > 3 * 60:
        if positive and not negative:
            add('relief', 4.5); add('pride', 0.5)
        else:
            add('relief', 0.4)

    if not scores:
        return 'contentment', MOOD_TAGS['contentment'], 'neutral'
    # emotional signals beat the calm default if tied
    emo = max(scores.items(), key=lambda kv: (kv[1], kv[0] != 'contentment'))[0]
    if scores[emo] < 0.5:
        return 'contentment', MOOD_TAGS['contentment'], 'neutral'
    tag = MOOD_TAGS.get(emo, MOOD_TAGS['contentment'])
    if emo == 'pride' and elapsed > 15 * 60 and not negative:
        tag = '<|emotion:pride|><|prosody:expressive_high|>'
    if emo == 'relief' and elapsed > 3 * 60:
        tag = '<|emotion:relief|><|prosody:speed_slow|>'
    pace = mood_pace(tag)
    return emo, tag, pace


def choose_mood_tag(text):
    return choose_mood(text)[1]


def decorate_text(text, emo, elapsed):
    """Insert mood-appropriate paralinguistic styles/sfx and sentence pauses (audio only)."""
    text = re.sub(r'\s+', ' ', text).strip()
    try:
        sentences = re.split(r'(?<=[.!?…])\s+', text)
    except Exception:
        sentences = [text]
    if not sentences:
        return text
    low = text.lower()
    # Whisper / hush style on the sentence(s) about secrets
    whisper_re = re.compile(r"\b(secret|secrets|hush|quiet|shh|shush|whisper|between us|don'?t tell|private|confidential)\b", re.I)
    for i, sen in enumerate(sentences):
        if whisper_re.search(sen) and '<|style:whispering|>' not in sen:
            sentences[i] = '<|style:whispering|><|prosody:speed_slow|>' + sen
    first = sentences[0]
    if not first.lstrip().startswith('<|'):
        sfx = None
        if emo in ('shame', 'sadness'):
            sfx = '<|sfx:sigh|>Ahh, '
            if emo == 'sadness' and (re.search(r'\b(cry|crying|tears|sad)\b', low) or any(c in text for c in CRY_EMOJI)):
                sfx = '<|sfx:sniff|>Sff, '
        elif emo == 'relief' or (emo == 'pride' and elapsed > 15 * 60):
            sfx = '<|sfx:sigh|>Ahh, '
        elif emo == 'amusement' and not re.match(r'(?i)ha(ha|he)', first) and (re.search(r'\\b(haha|hehe|lol|funny|joke|joking|hilarious|laugh\\w*)\\b', low) or any(c in text for c in '😂🤣')):
            sfx = '<|sfx:laughter|>Haha, '
        elif emo == 'determination' and (re.search(r'\b(warning|warn|careful|important|urgent|attention|heads up|danger|dangerous|critical)\b', low) or any(c in text for c in WARN_EMOJI)):
            sfx = '<|sfx:cough|>Ahem, '
        elif re.search(r'\b(sneeze|sneezing|allergy|bless you)\b', first, re.I):
            sfx = '<|sfx:sneeze|>Achoo, '
        elif re.search(r'\b(sniff|sniffing|cold|flu)\b', first, re.I) and emo in ('sadness', 'shame', 'fear'):
            sfx = '<|sfx:sniff|>Sff, '
        elif re.search(r'\b(humming|hum|melody|song)\b', first, re.I) and emo in ('contentment', 'affection'):
            sfx = '<|sfx:humming|>Hmm, '
        if sfx:
            sentences[0] = sfx + first
    return ' '.join(sentences)


class StreamAbort(Exception):
    pass


def recvn(sock, n):
    b = b''
    while len(b) < n:
        d = sock.recv(n - len(b))
        if not d:
            raise EOFError('server closed connection')
        b += d
    return b


def request_chunk(chunk_text, on_pcm, abort_event=None):
    # One in-flight synthesis across all local clients (speak, narrator, wa-call,
    # synth). Multiple MCP calls plus the live loop used to pile up on the single
    # server and wait minutes; serialize and bound every request instead.
    os.makedirs(D, exist_ok=True)
    deadline = time.monotonic() + HIGGS_TIMEOUT
    timeout_msg = f'higgs: timed out after {HIGGS_TIMEOUT:g}s'
    with open(REQUEST_LOCK, 'w') as lockf:
        while True:
            if abort_event is not None and abort_event.is_set():
                raise StreamAbort()
            try:
                fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError(timeout_msg)
                time.sleep(0.05)
        try:
            # A one-shot call unloads the server when live mode is off; restart it
            # here under the lock if we were waiting while it got unloaded.
            if not port_open():
                ensure_server()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(timeout_msg)
            s = socket.create_connection(('127.0.0.1', PORT), timeout=min(10.0, remaining))
            try:
                payload = chunk_text.encode('utf-8')
                s.sendall(struct.pack('>If', len(payload), TEMP) + payload)
                while True:
                    if abort_event is not None and abort_event.is_set():
                        raise StreamAbort()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise RuntimeError(timeout_msg)
                    s.settimeout(remaining)
                    hdr = recvn(s, 5)
                    typ = hdr[0]
                    ln = struct.unpack('>I', hdr[1:])[0]
                    data = recvn(s, ln) if ln else b''
                    if typ == 1:
                        if abort_event is not None and abort_event.is_set():
                            raise StreamAbort()
                        on_pcm(data)
                    elif typ == 2:
                        return
                    elif typ == 3:
                        raise RuntimeError('higgs: ' + data.decode('utf-8', 'replace'))
                    else:
                        raise RuntimeError(f'bad frame type {typ}')
            except socket.timeout as exc:
                raise RuntimeError(timeout_msg) from exc
            finally:
                s.close()
        finally:
            try:
                fcntl.flock(lockf, fcntl.LOCK_UN)
            except OSError:
                pass


def write_wav_from_raw(raw: bytes, path: str):
    # float32le mono 24k -> 16bit PCM wav
    a = array.array('f'); a.frombytes(raw[:len(raw) - len(raw) % 4])
    pcm = array.array('h', (max(-32767, min(32767, int(x * 32767.0))) for x in a))
    tmp = path + '.tmp'
    with wave.open(tmp, 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    os.replace(tmp, path)


def render_bytes(text, auto_mood=False):
    tag = None
    pace = 'neutral'
    if auto_mood and MOOD != 'off' and not text.lstrip().startswith('<|'):
        emo, tag, pace = choose_mood(text)
        elapsed = 0
        try:
            elapsed = time.time() - os.path.getmtime(PROMPT_START)
            if elapsed < 0 or elapsed > 4 * 3600: elapsed = 0
        except Exception: pass
        text = decorate_text(normalize_text(text), emo, elapsed)
    else:
        text = normalize_text(text)
    chunks = split_text(text, pace=pace)
    if not chunks:
        return b''
    if tag:
        chunks = [tag + c for c in chunks]
    out = bytearray()
    gap = silence_bytes(CHUNK_GAP[pace])
    for i, c in enumerate(chunks):
        touch_last_use()
        request_chunk(c, out.extend)
        if i + 1 < len(chunks):
            out.extend(gap)
    touch_last_use()
    return bytes(out)


def speak(text):
    os.makedirs(D, exist_ok=True)
    with open(f'{D}/tts-speak.lock', 'w') as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            return _speak_locked(text)
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def _speak_locked(text):
    tag = None
    if MOOD != 'off' and not text.lstrip().startswith('<|'):
        emo, tag, pace = choose_mood(text)
        elapsed = 0
        try:
            elapsed = time.time() - os.path.getmtime(PROMPT_START)
            if elapsed < 0 or elapsed > 4 * 3600: elapsed = 0
        except Exception: pass
        text = decorate_text(normalize_text(text), emo, elapsed)
    else:
        pace = 'neutral'
        text = normalize_text(text)
    chunks = split_text(text, pace=pace)
    if not chunks:
        return
    if tag:
        chunks = [tag + c for c in chunks]
    # ensure echo-cancel sink exists and is unmuted
    sinks = subprocess.run(['pactl', 'list', 'short', 'sinks'], capture_output=True, text=True).stdout
    if SINK == 'claude_ec_sink' and SINK not in sinks:
        subprocess.run(['pactl', 'load-module', 'module-echo-cancel', 'source_name=claude_ec_source',
                        'sink_name=claude_ec_sink', 'aec_method=webrtc', 'rate=24000', 'channels=1'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(['pactl', 'set-sink-mute', SINK, '0'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if SINK == 'claude_ec_sink':
        subprocess.run(['pactl', 'set-source-volume', '@DEFAULT_SOURCE@', '90%'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(['pactl', 'set-source-volume', 'claude_ec_source', '100%'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    raw_path = f'{D}/tts.raw'
    os.makedirs(D, exist_ok=True)
    raw_f = open(raw_path, 'wb')
    q = queue.Queue(maxsize=256)
    abort = threading.Event()
    vol = os.environ.get('CLAUDE_VOICE_TTS_VOLUME', '39321')
    speaking = f'{HOME}/.claude/voice-speaking'
    open(speaking, 'w').close()
    pa = subprocess.Popen(['paplay', '--device=' + SINK, '--raw', '--format=float32le',
                           '--rate', str(SR), '--channels', '1', '--volume=' + vol],
                          stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with open(f'{HOME}/.claude/voice-tts.pid', 'w') as f:
        f.write(str(pa.pid))

    def writer():
        try:
            while True:
                item = q.get()
                if item is None:
                    break
                pa.stdin.write(item)
                pa.stdin.flush()
        except (BrokenPipeError, OSError):
            abort.set()
        finally:
            try:
                pa.stdin.close()
            except Exception:
                pass

    def _terminate(signum, frame):
        raise SystemExit(128 + signum)

    old_term = signal.signal(signal.SIGTERM, _terminate)
    wt = threading.Thread(target=writer, daemon=True)
    wt.start()
    try:
        gap = silence_bytes(CHUNK_GAP[pace])
        for idx, c in enumerate(chunks):
            if abort.is_set():
                break
            def on_pcm(data):
                if abort.is_set():
                    raise StreamAbort()
                raw_f.write(data)
                while True:
                    try:
                        q.put(data, timeout=0.5)
                        break
                    except queue.Full:
                        if abort.is_set() or pa.poll() is not None:
                            raise StreamAbort()
            touch_last_use()
            try:
                request_chunk(c, on_pcm, abort)
                if idx + 1 < len(chunks):
                    on_pcm(gap)
            except StreamAbort:
                break
            except BrokenPipeError:
                break
        touch_last_use()
        raw_f.close()
        # write replay wav as soon as synthesis finished (before playback ends)
        try:
            if os.path.getsize(raw_path) > 0:
                write_wav_from_raw(open(raw_path, 'rb').read(), f'{D}/last-tts.wav')
        except Exception:
            pass
        q.put(None)
        # Playback runs in realtime while synthesis runs ~3x faster: the writer stays
        # blocked on the paplay pipe until the whole reply has played, so wait without a
        # timeout. Barge-in/stop kills paplay, which unblocks the writer via BrokenPipe.
        wt.join()
        pa.wait()
    except Exception:
        abort.set()
        try:
            pa.kill()
        except Exception:
            pass
        raise
    finally:
        abort.set()
        signal.signal(signal.SIGTERM, old_term)
        try:
            if pa.poll() is None:
                pa.kill()
        except Exception:
            pass
        try:
            raw_f.close()
        except Exception:
            pass
        for p in (raw_path, f'{HOME}/.claude/voice-tts.pid'):
            try:
                if p.endswith('.pid'):
                    # only remove our pid file if it still names our paplay
                    if open(p).read().strip() == str(pa.pid):
                        os.unlink(p)
                else:
                    os.unlink(p)
            except Exception:
                pass
        try:
            os.unlink(speaking)
        except Exception:
            pass


WA_TAGS = [
    (r'\[whispering\]', '<|style:whispering|>'),
    (r'\[sigh\]', '<|sfx:sigh|>Ahh, '),
    (r'\[groan\]', '<|emotion:helplessness|>Ugh, '),
    (r'\[crying\]', '<|sfx:crying|>Boohoo, '),
    (r'\[sniff\]', '<|sfx:sniff|>Sff, '),
    (r'\[laugh\]', '<|sfx:laughter|>Haha, '),
    (r'\[chuckle\]', '<|emotion:amusement|>Hehe, '),
    (r'\[gasp\]', '<|emotion:surprise|>'),
    (r'\[surprised\]', '<|emotion:surprise|>'),
    (r'\[happy\]', '<|emotion:elation|>'),
    (r'\[angry\]', '<|emotion:anger|>'),
    (r'\[fear\]', '<|emotion:fear|>'),
    (r'\[sarcastic\]', '<|emotion:bitterness|>'),
    (r'\[dramatic\]', '<|prosody:expressive_high|>'),
    (r'\[narration\]', '<|emotion:contemplation|>'),
    (r'\[advertisement\]', '<|emotion:enthusiasm|>'),
    (r'\[shush\]', '<|style:whispering|><|prosody:speed_slow|>'),
    (r'\[clear throat\]', '<|sfx:cough|>Ahem, '),
    (r'\[cough\]', '<|sfx:cough|>Ahem, '),
]


def translate_tags(text):
    for pat, rep in WA_TAGS:
        text = re.sub(pat, rep, text, flags=re.I)
    return text


def synth_to_file(text, out_path, mp3=False, loudnorm=True):
    raw = render_bytes(text)
    tmp_wav = out_path + '.wav.tmp'
    write_wav_from_raw(raw, tmp_wav)
    if mp3 or out_path.lower().endswith('.mp3'):
        tw = out_path + '.src.wav'
        os.replace(tmp_wav, tw)
        af = 'loudnorm=I=-16:TP=-1.5' if loudnorm else 'anull'
        cmd = ['ffmpeg', '-y', '-loglevel', 'error', '-i', tw, '-af', af, '-b:a', '48k', out_path]
        subprocess.run(cmd, check=True)
        try: os.unlink(tw)
        except OSError: pass
    else:
        os.replace(tmp_wav, out_path)


def wa_call(argv):
    p = argparse.ArgumentParser()
    p.add_argument('--voice', default='monika')
    p.add_argument('--text')
    p.add_argument('--write-media')
    p.add_argument('--list-voices', action='store_true')
    p.add_argument('--exaggeration', default=None)
    p.add_argument('--lang', default=None)
    p.add_argument('--speed', type=float, default=1.0)
    a, _ = p.parse_known_args(argv)
    if a.list_voices:
        print('monika'); return
    if not a.text or not a.write_media:
        sys.exit('--text and --write-media are required')
    text = translate_tags(a.text)
    synth_to_file(text, a.write_media, mp3=a.write_media.lower().endswith('.mp3'), loudnorm=True)


def main():
    if len(sys.argv) < 2:
        sys.exit('usage: higgs-tts.py speak|synth|ensure-server|wa-call ...')
    mode = sys.argv[1]
    if mode == 'ensure-server':
        ensure_server(); return
    if mode == 'watchdog':
        watchdog(); return
    try:
        if mode == 'speak':
            ap = argparse.ArgumentParser()
            ap.add_argument('--text')
            ap.add_argument('--text-file')
            a = ap.parse_args(sys.argv[2:])
            if a.text_file:
                text = open(a.text_file, encoding='utf-8').read()
                try: os.unlink(a.text_file)
                except OSError: pass
            else:
                text = a.text or sys.stdin.read()
            speak(text)
            return
        if mode == 'synth':
            ap = argparse.ArgumentParser()
            ap.add_argument('--text'); ap.add_argument('--text-file')
            ap.add_argument('--out', required=True)
            a = ap.parse_args(sys.argv[2:])
            text = open(a.text_file, encoding='utf-8').read() if a.text_file else (a.text or '')
            synth_to_file(text, a.out, mp3=a.out.lower().endswith('.mp3'), loudnorm=False)
            return
        if mode == 'wa-call':
            wa_call(sys.argv[2:]); return
        sys.exit('unknown mode ' + mode)
    finally:
        if mode in ('speak', 'synth', 'wa-call'):
            cleanup_if_not_live()


if __name__ == '__main__':
    main()
