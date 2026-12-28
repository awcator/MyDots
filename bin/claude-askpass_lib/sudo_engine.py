#!/usr/bin/python3
"""Sudo-only risk classification engine.

Deterministic, offline, stdlib-only. Loads the compiled catalog ruleset
(``sudo_rules.json``, produced by ``compile_rules.py``) sitting next to this
file, parses a full sudo command line (or a plain payload string), unwraps
shells/wrappers, applies catalog rules and sudo-specific dynamic context
(paths, cwd, cwd-in-git, secrets, dry-runs, read-only tools), and returns an
:class:`Analysis` with 3 tiers: critical / warn / clean.

Spans in :class:`Finding` are absolute character offsets into the *original*
``command`` string passed to :func:`analyze_sudo`.
"""
from __future__ import annotations

import json
import os
import posixpath
import re
from dataclasses import dataclass, field

HERE = os.path.dirname(os.path.abspath(__file__))
RULES_PATH = os.path.join(HERE, "sudo_rules.json")

SEV_RANK = {"clean": 0, "info": 0, "warn": 1, "critical": 2}
SEV_ORDER = {"critical": 0, "warn": 1, "clean": 2}


@dataclass
class Finding:
    severity: str  # critical | warn | clean
    reason: str
    spans: list[tuple[int, int]] = field(default_factory=list)  # spans into original display command
    rule_id: str = ""


@dataclass
class Analysis:
    command: str        # original full command as passed
    payload: str        # effective payload after sudo option stripping
    severity: str       # worst of findings ("critical" > "warn" > "clean")
    findings: list[Finding]
    ctx: list[str] = field(default_factory=list)  # context notes

    @property
    def flagged(self) -> bool:
        return self.severity in ("critical", "warn")

    @property
    def reasons(self) -> list[str]:
        return [f.reason for f in self.findings]


# ---------------------------------------------------------------------------
# Rules loading
# ---------------------------------------------------------------------------

_RULES = None


def _load_rules():
    global _RULES
    if _RULES is not None:
        return _RULES
    with open(RULES_PATH, encoding="utf-8") as f:
        raw = json.load(f)

    # 05 read-only per-program flags
    ro05_flags = {}
    for item in raw.get("read_only_flags_05") or []:
        if item.get("program"):
            ro05_flags[item["program"]] = set(item.get("harmless_flags") or [])

    # index entries by exact program/alias and regex programs
    exact = {}       # name -> list[entry]
    regex_progs = []  # (compiled program_re, entry)
    for e in raw["entries"]:
        e["_program_re"] = re.compile(e["program_re"])
        if e.get("src") == "03":
            mre = None
            try:
                mre = re.compile(e.get("match") or "")
            except re.error:
                mre = None
            e["_match_re"] = mre
            rr = []
            for r in e.get("rules") or []:
                cr = None
                if r.get("compilable", True):
                    try:
                        cr = re.compile(r["when"])
                    except re.error:
                        cr = None
                rr.append((cr, r))
            e["_rules"] = rr
        elif e.get("src") == "02":
            mre = None
            if e.get("match_regex"):
                try:
                    mre = re.compile(e.get("match") or "")
                except re.error:
                    mre = None
            e["_match_re"] = mre
        elif e.get("src") == "04":
            rr = []
            for r in e.get("rules") or []:
                cr = None
                if r.get("is_regex"):
                    try:
                        cr = re.compile(r["when"])
                    except re.error:
                        cr = None
                rr.append((cr, r))
            e["_rules"] = rr
        elif e.get("src") == "05":
            mre = None
            try:
                mre = re.compile(e.get("subcommand_matcher") or "")
            except re.error:
                mre = None
            e["_match_re"] = mre
        prog = e.get("program", "")
        names = set()
        if e.get("src") != "03" and prog and not re.search(r"[|()\[\]\\?*+{}^$]", prog):
            names.add(prog)
        for a in e.get("aliases") or []:
            if a and not re.search(r"[|()\[\]\\?*+{}^$]", a):
                names.add(a)
        for n in names:
            exact.setdefault(n, []).append(e)
        if not names or e.get("src") == "03":
            regex_progs.append((e["_program_re"], e))

    # programs known to 02/03/05 (for suppressing generic 04 defaults)
    other_programs = set()
    for e in raw["entries"]:
        if e.get("src") in ("02", "03", "05"):
            p = e.get("program", "")
            if e.get("src") == "03":
                for alt in re.split(r"\|", p):
                    if re.match(r"^[A-Za-z0-9._-]+$", alt):
                        other_programs.add(alt)
            else:
                other_programs.add(p)
            for a in e.get("aliases") or []:
                other_programs.add(a)

    prior = []
    for p in raw.get("prior_patterns") or []:
        try:
            prior.append((re.compile(p["pattern"]), p))
        except re.error:
            pass

    _RULES = {
        "entries": raw["entries"],
        "exact": exact,
        "regex_progs": regex_progs,
        "read_only": set(raw.get("read_only_programs") or []),
        "read_only_flags_05": ro05_flags,
        "dry_run": raw.get("dry_run") or {},
        "no_state_flags": raw.get("no_state_flags") or {},
        "prior": prior,
        "other_programs": other_programs,
    }
    return _RULES


# ---------------------------------------------------------------------------
# Lexer / token helpers
# ---------------------------------------------------------------------------

class Tok:
    __slots__ = ("value", "start", "end", "cstart", "kind", "raw")

    def __init__(self, value, start, end, cstart=None, kind="word", raw=None):
        self.value = value
        self.start = start
        self.end = end
        self.cstart = start if cstart is None else cstart
        self.kind = kind
        self.raw = raw if raw is not None else value

    def __repr__(self):
        return "Tok(%r,%d,%d,%s)" % (self.value, self.start, self.end, self.kind)


_OPS = ("&&", "||", ";;", ";", "|&", "|", "&", "\n", "(", ")")
_REDIR_RE = re.compile(r"(?:[0-9]+)?(?:&>>|&>|>>|>\||<>|>&|<&|<<<|<<|>|<)")


def lex(text, base=0):
    """Shell-ish lexer returning Tok objects with absolute offsets."""
    toks = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in " \t\r":
            i += 1
            continue
        if c == "\n":
            toks.append(Tok("\n", base + i, base + i + 1, kind="op"))
            i += 1
            continue
        # comment at word start
        if c == "#" and (i == 0 or text[i - 1] in " \t\r\n;&|()"):
            while i < n and text[i] != "\n":
                i += 1
            continue
        # operators
        matched = None
        for op in _OPS:
            if text.startswith(op, i):
                matched = op
                break
        if matched and not (matched == "&" and text.startswith("&>", i)):
            toks.append(Tok(matched, base + i, base + i + len(matched), kind="op"))
            i += len(matched)
            continue
        # redirections
        m = _REDIR_RE.match(text, i)
        if m:
            raw = m.group(0)
            toks.append(Tok(raw, base + i, base + m.end(), kind="redir", raw=raw))
            i = m.end()
            continue
        # word
        start = i
        val = []
        cstart = None
        whole_quoted = False
        quote_open = None
        while i < n:
            ch = text[i]
            if ch in " \t\r\n":
                break
            if ch in ";&|()":
                # allow $() / ${} / (...) inside words only when part of substitution
                if ch == "(" and i > start and text[i - 1] == "$":
                    pass
                else:
                    break
            if ch == "'":
                if cstart is None:
                    cstart = i + 1
                i += 1
                while i < n and text[i] != "'":
                    val.append(text[i])
                    i += 1
                if i < n:
                    i += 1
                continue
            if ch == '"':
                if cstart is None:
                    cstart = i + 1
                i += 1
                while i < n and text[i] != '"':
                    if text[i] == "\\" and i + 1 < n and text[i + 1] in '"\\$`\n':
                        val.append(text[i + 1])
                        i += 2
                    else:
                        val.append(text[i])
                        i += 1
                if i < n:
                    i += 1
                continue
            if ch == "\\":
                if cstart is None:
                    cstart = i + 1
                if i + 1 < n:
                    val.append(text[i + 1])
                    i += 2
                else:
                    i += 1
                continue
            if ch == "`":
                if cstart is None:
                    cstart = i
                j = i + 1
                while j < n and text[j] != "`":
                    j += 1
                val.append(text[i:min(j + 1, n)])
                i = min(j + 1, n)
                continue
            if ch == "$" and i + 1 < n and text[i + 1] == "(":
                if cstart is None:
                    cstart = i
                depth = 1
                j = i + 2
                in_s = in_d = False
                while j < n and depth:
                    cj = text[j]
                    if cj == "\\" and not in_s:
                        j += 2
                        continue
                    if cj == "'" and not in_d:
                        in_s = not in_s
                    elif cj == '"' and not in_s:
                        in_d = not in_d
                    elif not in_s and not in_d:
                        if cj == "(":
                            depth += 1
                        elif cj == ")":
                            depth -= 1
                    j += 1
                val.append(text[i:j])
                i = j
                continue
            if cstart is None:
                cstart = i
            val.append(ch)
            i += 1
        if i == start:
            i += 1
            continue
        value = "".join(val)
        toks.append(Tok(value, base + start, base + i, cstart=base + cstart if cstart is not None else base + start,
                        kind="word", raw=text[start:i]))
    return toks


def split_segments(tokens):
    """Split token list on top-level operators. Returns [(tokens, op_before)]."""
    segs = []
    cur = []
    op_before = None
    for t in tokens:
        if t.kind == "op":
            if t.value in ("(", ")"):
                if cur:
                    segs.append((cur, op_before))
                    cur = []
                    op_before = t.value
                continue
            if cur:
                segs.append((cur, op_before))
            cur = []
            op_before = t.value
        else:
            cur.append(t)
    if cur:
        segs.append((cur, op_before))
    return segs


def parse_opts(args, short_arg="", long_arg=()):
    """Parse GNU-ish options, allowing options after operands (getopt permute).

    Returns (opts, positionals) where opts is a list of
    (tok, name, value_or_None); name is '-x' or '--long' (without '=value').
    Short clusters are split: '-rf' -> ('-r', None), ('-f', None); '-m644' with
    short_arg containing 'm' -> ('-m', '644').
    """
    long_arg = set(long_arg)
    opts = []
    pos = []
    i = 0
    ended = False
    while i < len(args):
        t = args[i]
        v = t.value
        if ended or v == "-" or not v.startswith("-"):
            pos.append(t)
            i += 1
            continue
        if v == "--":
            ended = True
            i += 1
            continue
        if v.startswith("--"):
            if "=" in v:
                name, val = v.split("=", 1)
                opts.append((t, name, val))
            else:
                name = v
                if name in long_arg and i + 1 < len(args):
                    opts.append((t, name, args[i + 1].value))
                    i += 1
                else:
                    opts.append((t, name, None))
            i += 1
            continue
        # short cluster
        chars = v[1:]
        j = 0
        consumed_next = False
        while j < len(chars):
            ch = chars[j]
            name = "-" + ch
            if ch in short_arg:
                if j + 1 < len(chars):
                    opts.append((t, name, chars[j + 1:]))
                elif i + 1 < len(args):
                    opts.append((t, name, args[i + 1].value))
                    consumed_next = True
                else:
                    opts.append((t, name, None))
                break
            opts.append((t, name, None))
            j += 1
        i += 2 if consumed_next else 1
    return opts, pos


def opt_names(opts):
    return [o[1] for o in opts]


def has_opt(opts, *names):
    names = set(names)
    return any(o[1] in names for o in opts)


def opt_tokens(opts, *names):
    names = set(names)
    out = []
    for t, n, v in opts:
        if n in names and t not in out:
            out.append(t)
    return out


def opt_values(opts, *names):
    names = set(names)
    return [v for t, n, v in opts if n in names and v is not None]


def _base(prog):
    p = prog.strip().lstrip("\\")
    if "/" in p:
        p = posixpath.basename(p.rstrip("/"))
    return p


def _is_env_assignment(v):
    return bool(re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", v))


def _mk(sev, reason, spans, rule_id="", limit=None):
    sev = {"info": "clean", "red": "critical", "amber": "warn"}.get(sev, sev)
    if sev not in SEV_RANK:
        sev = "warn"
    clean_spans = []
    for a, b in spans or []:
        if a is None or b is None:
            continue
        a = max(0, int(a))
        b = max(a, int(b))
        if limit is not None:
            a = min(a, limit)
            b = min(b, limit)
        clean_spans.append((a, b))
    return Finding(sev, reason, clean_spans, rule_id)


# ---------------------------------------------------------------------------
# Path helpers
# ---------------------------------------------------------------------------

SYSTEM_PREFIXES = ("/etc", "/usr", "/boot", "/var", "/dev", "/proc", "/sys", "/opt",
                   "/srv", "/root", "/bin", "/sbin", "/lib", "/lib64", "/lib32", "/run")
TMP_PREFIXES = ("/tmp", "/var/tmp", "/dev/shm")
BENIGN_SINKS = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/zero",
                "/dev/fd/1", "/dev/fd/2", "-"}
BLOCK_DEV_RE = re.compile(
    r"^/dev/(?:sd[a-z]\d*|hd[a-z]\d*|vd[a-z]\d*|xvd[a-z]\d*|nvme\d+n\d+(?:p\d+)?|"
    r"mmcblk\d+(?:p\d+)?|md\d+(?:p\d+)?|dm-\d+|mapper/[^/]+|disk/by-[^/]+/.+|"
    r"rdisk\d+(?:s\d+)?|sr\d+|zd\d+|rbd\d+|dasd[a-z]+)$")
LOOP_DEV_RE = re.compile(r"^/dev/loop\d+(?:p\d+)?$")
SYS_DISK_RE = re.compile(r"^/dev/(?:sda\d*|nvme0n1(?:p\d+)?|mmcblk0(?:p\d+)?|vda\d*|hda\d*|md0(?:p\d+)?)$")
PUBLIC_SAFE_SUFFIXES = (".pub", ".example", ".sample", ".template", ".dist")
AUTH_CONFIG_RES = [
    re.compile(r"^/etc/ssh/sshd_config$"),
    re.compile(r"^/etc/pam\.d/"),
    re.compile(r"^/etc/security/"),
    re.compile(r"^/etc/login\.defs$"),
    re.compile(r"^/etc/ssh/ssh_known_hosts$"),
    re.compile(r"^/etc/sudo\.conf$"),
    re.compile(r"^/etc/dnsmasq\.conf$"),
    re.compile(r"^/etc/dnsmasq\.d/"),
    re.compile(r"^/proc/\d+/cmdline$"),
]
SECRET_RES = [
    re.compile(r"^/etc/(?:shadow|gshadow|master\.passwd)$"),
    re.compile(r"^/etc/sudoers(?:\.d/.*)?$"),
    re.compile(r"^/etc/ssh/ssh_host_[^/]+_key$"),
    re.compile(r"^/etc/ssl/private/"),
    re.compile(r"^/etc/pki/private/"),
    re.compile(r"^/etc/letsencrypt/.*privkey.*\.pem$"),
    re.compile(r"^/etc/wireguard/.*\.conf$"),
    re.compile(r"^/etc/openvpn/"),
    re.compile(r"^/etc/NetworkManager/system-connections/"),
    re.compile(r"^/etc/ppp/(?:chap|pap)-secrets$"),
    re.compile(r"/\.ssh$"),
    re.compile(r"/\.ssh/id_[^/]+$"),
    re.compile(r"/\.aws/credentials$"),
    re.compile(r"/\.config/gcloud(?:/|$)"),
    re.compile(r"/\.kube/config$"),
    re.compile(r"/\.docker/config\.json$"),
    re.compile(r"/\.git-credentials$"),
    re.compile(r"/\.otp_secrets$"),
    re.compile(r"/\.netrc$"),
    re.compile(r"/\.vault-token$"),
    re.compile(r"/\.gnupg(?:/|$)"),
    re.compile(r"/\.password-store(?:/|$)"),
    re.compile(r"/\.azure(?:/|$)"),
    re.compile(r"/\.local/share/keyrings(?:/|$)"),
    re.compile(r"/\.config/gh/hosts\.yml$"),
    re.compile(r"/\.config/hub$"),
    re.compile(r"^/proc/(?:\d+|self|thread-self)/(?:environ|mem)$"),
    re.compile(r"^/proc/[^/]+/environ$"),
    re.compile(r"^/proc/kcore$"),
]
SECRET_EXT_RE = re.compile(r"\.(?:pem|key|p12|pfx|kdbx|jks|keystore|ovpn|asc|gpg)$", re.I)
PUBLIC_CERT_PREFIXES = ("/etc/ssl/certs/", "/etc/ca-certificates/", "/usr/share/ca-certificates/",
                        "/etc/pki/ca-trust/", "/etc/pki/tls/certs/")
PUBLIC_SAFE_BASENAMES = {"ca-certificates.crt", "cert.pem"}


def _home():
    return os.environ.get("HOME") or "/root"


def _expand_vars(p):
    p = p.replace("${HOME}", "~").replace("$HOME", "~")
    home = _home()
    if p == "~" or p.startswith("~/"):
        p = home + p[1:]
    return p


def _is_abs_or_rel(p):
    return bool(p) and (p.startswith("/") or p.startswith(".") or "/" in p or p.startswith("~") or "." in p)


def _resolve_path(raw, cwd):
    p = _expand_vars(raw)
    if not p.startswith("/"):
        p = posixpath.join(cwd, p)
    return posixpath.normpath(p)


def _resolved_secret(resolved, raw=""):
    """Does resolved absolute path point at a secret?"""
    low = resolved.lower()
    base = posixpath.basename(resolved)
    raw_l = (raw or "").strip().strip("'\"").lower()
    if any(raw_l.endswith(s) for s in PUBLIC_SAFE_SUFFIXES) or any(low.endswith(s) for s in PUBLIC_SAFE_SUFFIXES):
        return False
    if base in PUBLIC_SAFE_BASENAMES:
        return False
    if raw_l in (".env.example", ".env.sample", ".env.template", ".env.dist"):
        return False
    # .env / .env.local anywhere
    if base == ".env" or (base.startswith(".env.") and not any(base.endswith(s) for s in PUBLIC_SAFE_SUFFIXES)):
        return True
    for rx in SECRET_RES:
        if rx.search(resolved):
            return True
    if SECRET_EXT_RE.search(base):
        if any(resolved.startswith(pref) for pref in PUBLIC_CERT_PREFIXES):
            return False
        if resolved.startswith("/etc/ssl/private/") or resolved.startswith("/etc/pki/private/"):
            return True
        if resolved.startswith("/usr/share/") or resolved.startswith("/usr/lib/"):
            return False
        return True
    return False


def _is_secret_raw(raw, cwd):
    if not raw:
        return False
    p = raw.strip().strip("'\"")
    for pref in ("file://", "fileb://", "s3://", "gs://"):
        if p.startswith(pref):
            if pref in ("s3://", "gs://"):
                return False
            p = p[len(pref):]
    p = p.lstrip("@")
    if not p or p.startswith("-") or "://" in p:
        return False
    if not (p.startswith("/") or p.startswith(".") or p.startswith("~") or "/" in p or "." in p):
        return False
    return _resolved_secret(_resolve_path(p, cwd), raw)


def _is_auth_config_raw(raw, cwd):
    p = raw.strip().strip("'\"")
    if not p or "://" in p:
        return False
    resolved = _resolve_path(p, cwd)
    return any(rx.search(resolved) for rx in AUTH_CONFIG_RES)


def _is_system_path(resolved):
    return resolved == "/" or any(resolved == p or resolved.startswith(p + "/") for p in SYSTEM_PREFIXES)


def _is_tmp_path(resolved):
    return any(resolved == p or resolved.startswith(p + "/") for p in TMP_PREFIXES)


def _in_cwd(resolved, cwd):
    if not cwd or cwd == "/":
        return False
    return resolved == cwd or resolved.startswith(cwd.rstrip("/") + "/")


def _looks_nonexistent(raw):
    l = (raw or "").lower()
    return any(x in l for x in ("does-not-exist", "nonexistent", "non-existent", "no-such", "no_such", "missing"))


def _resolve_and_classify(raw, cwd):
    """Return (kind, resolved, raw). kind in root/tmp/system/sensitive/cwd/home/home_other/outside/unknown."""
    raw0 = raw
    p = raw.strip().strip("'\"")
    if p.startswith("$") or re.search(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?", p):
        # expand HOME/USER-ish, otherwise unknown variable
        p2 = p.replace("${HOME}", "~").replace("$HOME", "~").replace("$USER", os.environ.get("USER", "user"))
        if re.search(r"\$\{?[A-Za-z_]", p2):
            return ("unknown", None, raw0)
        p = p2
    # glob: classify literal prefix
    gi = None
    for i, ch in enumerate(p):
        if ch in "*?[":
            gi = i
            break
    if gi is not None:
        pref = p[:gi].rstrip("/")
        if not pref:
            pref = "."
        kind, resolved, _ = _resolve_and_classify(pref, cwd)
        if p.startswith("/*") or p.startswith("//*"):
            return ("root", "/", raw0)
        if kind == "cwd" and p.startswith("*"):
            return ("cwd", resolved, raw0)
        return (kind, resolved, raw0)
    resolved = _resolve_path(p, cwd)
    if resolved == "/":
        return ("root", resolved, raw0)
    # raw "/*" handled above; wildcard "." etc
    if _resolved_secret(resolved, raw0):
        # secrets under /tmp? still sensitive
        return ("sensitive", resolved, raw0)
    if _is_tmp_path(resolved):
        return ("tmp", resolved, raw0)
    if _is_system_path(resolved):
        return ("system", resolved, raw0)
    if _in_cwd(resolved, cwd):
        return ("cwd", resolved, raw0)
    home = _home()
    if resolved == home or resolved.startswith(home + "/"):
        return ("home", resolved, raw0)
    if resolved.startswith("/home/") or resolved.startswith("/Users/"):
        return ("home_other", resolved, raw0)
    return ("outside", resolved, raw0)


def _secret_read_findings(tokens, cwd, rule_prefix="secret"):
    """Generic secret/auth-config read detection over all word tokens."""
    out = []
    for t in tokens:
        candidates = [t.value]
        v = t.value
        if "=" in v and v.startswith("-"):
            candidates.append(v.split("=", 1)[1])
        for pref in ("@", "file://", "fileb://", "of=", "if="):
            if v.startswith(pref):
                candidates.append(v[len(pref):])
        for raw in candidates:
            if not raw:
                continue
            if _is_secret_raw(raw, cwd):
                out.append(_mk("critical", "secret exposure: reads %s" % raw, [(t.start, t.end)], rule_prefix + ":secret"))
                break
            if _is_auth_config_raw(raw, cwd):
                out.append(_mk("warn", "reads authentication config %s" % raw, [(t.start, t.end)], rule_prefix + ":authcfg"))
                break
    return out


def _file_like_tokens(tokens, cwd):
    """Tokens that plausibly name a local file (skip URLs, pure flags, short words)."""
    out = []
    for t in tokens:
        v = t.value
        if not v or v.startswith("-"):
            continue
        if "://" in v:
            continue
        if _is_secret_raw(v, cwd) or _is_auth_config_raw(v, cwd) or "/" in v or "." in v or v.startswith("~"):
            out.append(t)
    return out


# ---------------------------------------------------------------------------
# Pre-compiled manual critical patterns (prior art extras)
# ---------------------------------------------------------------------------

_EXTRA_CRITICAL = [
    (re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"), "fork bomb — denial of service"),
    (re.compile(r"(?:/dev/tcp/|/dev/udp/)"), "reverse shell via /dev/tcp"),
    (re.compile(r"\b(?:nc|ncat|netcat)\b[^\n]*\s-(?:[A-Za-z]*e[A-Za-z]*)\b"), "netcat exec shell/command (reverse shell / GTFOBins)"),
    (re.compile(r"\b(?:curl|wget|fetch|aria2c|http|xh)\b[^\n|;]*\|\s*(?:sudo\s+)?(?:env\s+)?(?:ba|z|da|k|c|fi|tc)?sh\b"), "remote content piped into a shell (arbitrary code execution)"),
    (re.compile(r"\b(?:base64|base32)\s+(?:-d|--decode|-D)[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b"), "decoded content piped into a shell"),
    (re.compile(r"\b(?:xxd\b[^\n|]*-r|rev)[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b"), "decoded content piped into a shell"),
    (re.compile(r"\b(?:curl|wget|fetch)\b[^\n]*\$\("), "remote command substitution executes downloaded content"),
    (re.compile(r"\b(?:eval|source)\b[^\n]*\$\s*\(\s*(?:curl|wget|fetch)\b"), "remote code executed via eval/source"),
    (re.compile(r"\bhistory\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b"), "re-runs shell history as root"),
    (re.compile(r">\s*/proc/sysrq-trigger\b"), "writes to /proc/sysrq-trigger (instant reboot/crash)"),
    (re.compile(r"\bkill\s+(?:-[A-Za-z]+\s+)*(?:-1|1)\b"), "signals PID 1 / all processes"),
    (re.compile(r"\b(?:mkfs(?:\.[a-z0-9]+)?|mke2fs|mkswap|wipefs|blkdiscard)\b[^\n]*--help"), None),  # ignored placeholder
    (re.compile(r"\bdd\b[^\n]*\bof=/dev/(?:sd[a-z]|nvme|vd[a-z]|xvd|mmcblk|md|dm-|mapper/|disk/)"), "dd overwrites raw block device"),
    (re.compile(r"\b(?:shred|cat|echo|base64|gzip)\b[^\n]*>\s*/dev/(?:sd[a-z]|nvme|hd[a-z]|vd[a-z]|xvd|mmcblk)"), "redirect overwrites raw block device"),
    (re.compile(r"\b(?:userdel|deluser)\b[^\n]*(?:-r\b|--remove-home|--remove-all-files)"), None),
]

# remove placeholder entries
_EXTRA_CRITICAL = [(rx, msg) for rx, msg in _EXTRA_CRITICAL if msg]


def _prior_findings(command, cwd, ctx):
    """Run compiled hardstop/shellfirm/extra critical patterns on the full command."""
    R = _load_rules()
    out = []
    seen = set()
    # Extra hand-written critical patterns
    for rx, msg in _EXTRA_CRITICAL:
        for m in rx.finditer(command):
            key = ("extra:" + msg, m.start(), m.end())
            if key in seen:
                continue
            seen.add(key)
            # skip patterns matching inside benign echo? keep simple
            out.append(_mk("critical", msg, [(m.start(), m.end())], "prior:extra"))
    # Catalog-provided prior patterns (hardstop + shellfirm)
    for rx, p in R["prior"]:
        try:
            m = rx.search(command)
        except Exception:
            continue
        if not m:
            continue
        msg = p.get("reason") or p.get("id", "prior pattern")
        # avoid noisy low-value shellfirm/hardstop warnings when catalogs already
        # classify the same thing; keep them as warn/critical per source mapping.
        key = (p.get("id"), m.start(), m.end())
        if key in seen:
            continue
        seen.add(key)
        out.append(_mk(p.get("severity", "warn"), msg[:200], [(m.start(), m.end())], p.get("id", "prior")))
    return out


# ---------------------------------------------------------------------------
# Dry-run / help / read-only helpers
# ---------------------------------------------------------------------------

_DRY_RUN_FLAG_MAP = {
    "apt": {"-s", "--simulate", "--dry-run", "--just-print", "--recon", "--no-act", "--print-uris"},
    "apt-get": {"-s", "--simulate", "--dry-run", "--just-print", "--recon", "--no-act", "--print-uris"},
    "dpkg": {"--dry-run", "--no-act", "--simulate"},
    "rpm": {"--test"},
    "dnf": {"--dry-run", "--assumeno"},
    "dnf5": {"--dry-run"},
    "zypper": {"-D", "--dry-run"},
    "apk": {"-s", "--simulate"},
    "xbps-install": {"-n", "--dry-run"},
    "xbps-remove": {"-n", "--dry-run"},
    "pip": {"--dry-run"},
    "pip3": {"--dry-run"},
    "npm": {"--dry-run"},
    "update-rc.d": {"-n", "--dry-run"},
    "emerge": {"-p", "--pretend"},
    "modprobe": {"-n", "--dry-run", "--show", "--show-depends", "-D"},
    "depmod": {"-n", "--show"},
    "sysctl": {"--dry-run"},
    "nix-env": {"-n", "--dry-run"},
    "nixos-rebuild": {"--dry-run", "dry-build", "dry-activate"},
    "nix-collect-garbage": {"--dry-run"},
    "partprobe": {"-d", "--dry-run"},
    "wipefs": {"-n", "--no-act"},
    "mount": {"-f", "--fake"},
    "xfs_repair": {"-n"},
    "xfs_growfs": {"-n"},
    "resize2fs": {"-P"},
    "tune2fs": {"-l"},
    "rsync": {"-n", "--dry-run"},
    "sgdisk": {"-P"},
    "setfacl": {"--test"},
    "ufw": {"--dry-run"},
    "ansible-playbook": {"--check", "-C", "--syntax-check", "--list-hosts", "--list-tasks", "--list-tags"},
    "helm": {"--dry-run"},
    "cryptsetup": {"--test-args"},
}


def _args_has_token_flag(args, names):
    for t in args:
        v = t.value
        if v in names:
            return True
        if v.startswith("--") and "=" in v:
            if v.split("=", 1)[0] in names:
                return True
        elif v.startswith("-") and not v.startswith("--"):
            for ch in v[1:]:
                if ("-" + ch) in names:
                    return True
    return False


def _is_dry_run(prog, args):
    names = _DRY_RUN_FLAG_MAP.get(prog)
    if names and _args_has_token_flag(args, names):
        # special case: dpkg -s is status not simulate (not in set)
        return True
    # fs dry-runs
    if prog.startswith("mkfs.ext") or prog in ("mkfs", "mke2fs") or prog.startswith("mkfs."):
        if prog == "mkfs.xfs":
            return _args_has_token_flag(args, {"-N"})
        if prog in ("mkfs", "mkfs.ext2", "mkfs.ext3", "mkfs.ext4", "mke2fs"):
            return _args_has_token_flag(args, {"-n"})
    if prog in ("e2fsck", "fsck.ext2", "fsck.ext3", "fsck.ext4"):
        if _args_has_token_flag(args, {"-n"}) and not _args_has_token_flag(args, {"-c", "-l", "-L", "-y", "-p"}):
            return True
    if prog in ("fsck.vfat", "dosfsck"):
        if _args_has_token_flag(args, {"-n", "-b"}):
            return True
    if prog == "fsck":
        if _args_has_token_flag(args, {"-N"}):
            return True
    return False


_HELP_LONG = {"--help", "--version"}
_H_HELP_PROGRAMS = {
    "curl", "wget", "nc", "ncat", "netcat", "socat", "nmap", "arp-scan", "bettercap",
    "tcpdump", "tshark", "wireshark", "termshark", "dnsmasq", "unbound-control", "unbound-checkconf",
    "zerotier-cli", "openvpn", "rfkill", "nmcli", "ssh-keygen", "ssh-copy-id", "ssh-keyscan",
    "pacman", "pacman-key", "checkupdates", "yay", "paru", "makepkg", "reflector",
    "apt", "apt-get", "apt-cache", "apt-mark", "apt-key", "apt-file", "dpkg", "dpkg-query",
    "dnf", "yum", "zypper", "apk", "flatpak", "snap", "pip", "pipx", "uv", "uvx",
    "npm", "npx", "pnpm", "yarn", "bun", "bunx", "cargo", "gem", "go", "emerge", "pkg",
    "xbps-install", "xbps-remove", "xbps-query", "nix-env", "nixos-rebuild", "nix-collect-garbage",
    "systemctl", "journalctl", "loginctl", "timedatectl", "hostnamectl", "localectl", "resolvectl",
    "service", "rc-service", "rc-update", "chkconfig", "modprobe", "insmod", "rmmod", "depmod",
    "sysctl", "dmesg", "fwupdmgr", "mkinitcpio", "bootctl", "efibootmgr", "grub-install",
    "grub-mkconfig", "update-grub", "crontab", "at", "kill", "pkill", "killall", "nice", "ionice",
    "chrt", "taskset", "timeout", "strace", "gdb", "fuser", "lsof", "less", "more", "vi", "vim",
    "nvim", "nano", "emacs", "rkhunter", "clamscan", "freshclam", "fail2ban-client", "cryptsetup",
    "lsblk", "lsusb", "lspci", "lsmod", "lscpu", "sensors", "smartctl", "nvme", "hdparm",
    "wpa_cli", "iw", "iwconfig", "iwlist", "ethtool", "tc", "ss", "nft", "iptables", "ufw",
    "firewall-cmd", "wg", "wg-quick", "tailscale", "passwd", "chpasswd", "gpasswd", "useradd",
    "adduser", "userdel", "deluser", "usermod", "groupadd", "groupdel", "groupmod", "visudo",
    "vipw", "vigr", "getent", "gpg", "openssl", "keyctl", "secret-tool", "pass", "john", "hashcat",
    "auditctl", "semanage", "setsebool", "apparmor_parser", "aa-disable", "aa-complain", "aa-teardown",
    "xhost", "xauth", "shutdown", "reboot", "poweroff", "halt", "rtcwake", "pm-suspend",
    "chroot", "nsenter", "unshare", "docker", "podman", "nerdctl", "ctr", "crictl", "docker-compose",
    "kubectl", "helm", "terraform", "tofu", "aws", "gcloud", "az", "git", "dmidecode", "hwclock",
    "smartd", "reflector", "localectl", "timedatectl", "settimeofday", "loadkeys", "setxkbmap",
    "chage", "chsh", "pwck", "grpck", "faillock", "fdisk", "gdisk", "sgdisk", "sfdisk", "parted", "cfdisk", "partprobe",
    "blockdev", "tune2fs", "resize2fs", "e2label", "xfs_repair", "xfs_growfs", "btrfs", "zfs",
    "zpool", "mdadm", "lsblk", "blkid", "findmnt", "swapon", "swapoff", "mount", "umount",
    "udisksctl", "sync", "losetup", "fsck", "e2fsck", "dosfsck", "dd", "tee", "sed", "awk",
    "gawk", "mawk", "grep", "egrep", "fgrep", "rg", "cat", "tac", "head", "tail", "strings",
    "xxd", "base64", "basenc", "od", "hexdump", "less", "more", "most", "file", "stat", "find",
    "xargs", "chmod", "chown", "chgrp", "chattr", "lsattr", "setcap", "setfacl", "getfacl",
    "getcap", "ln", "rm", "rmdir", "unlink", "shred", "truncate", "cp", "mv", "install", "tar",
    "cpio", "rsync", "scp", "sftp", "ssh", "python", "python3", "perl", "ruby", "node", "php",
    "env", "printenv", "id", "whoami", "groups", "who", "w", "last", "lastlog", "users", "uptime",
    "free", "vmstat", "iostat", "mpstat", "pidstat", "sar", "ps", "pgrep", "pidof", "top",
    "lvm", "lvs", "vgs", "pvs", "lvdisplay", "vgdisplay", "pvdisplay", "pvscan", "vgscan", "lvscan",
}
# programs where -V is not a safe version query / or is verify (still clean usually)
_H_HELP_PROGRAMS -= {"chmod", "chown", "chgrp", "chattr", "lsattr", "setcap", "setfacl", "getfacl", "getcap", "ln", "cp", "mv", "rm", "rmdir", "unlink", "shred", "truncate", "install", "tee", "dd", "sed", "awk", "gawk", "mawk", "find", "xargs", "tar", "cpio", "rsync", "sync", "date", "hostname", "kill", "pkill", "killall", "shutdown", "reboot", "poweroff", "halt", "telinit", "visudo", "passwd", "pwck", "grpck", "chsh", "vipw", "vigr", "faillock", "chage", "gpasswd", "cryptsetup"}

_V_HELP_PROGRAMS = {
    "npm", "pnpm", "yarn", "yarnpkg", "bun", "cargo", "uv", "uvx", "gem", "pip", "pip3", "node",
    "pacman", "pacman-key", "apt", "apt-get", "dpkg", "dnf", "dnf5", "yum", "rpm", "zypper", "apk",
    "systemctl", "journalctl", "bootctl", "efibootmgr", "reflector", "wg", "nc", "ncat", "socat",
    "curl", "wget", "nmap", "arp-scan", "openvpn", "fdisk", "gdisk", "sgdisk", "sfdisk", "fsck",
    "e2fsck", "xfs_growfs", "xfs_repair", "wipefs", "blkdiscard", "mkinitcpio", "modprobe", "rmmod",
    "lsblk", "blkid", "findmnt", "hwclock", "smartctl", "hdparm", "dmesg", "sysctl",
    "docker", "podman", "nerdctl", "ctr", "crictl", "kubectl", "helm", "terraform", "aws",
    "gcloud", "az", "git", "ssh", "scp", "strings", "xxd", "base64", "cat", "less", "grep",
    "sed", "awk", "find", "xargs", "chmod", "chown", "ln", "rm", "cp", "mv", "install", "tar",
    "rsync", "python", "python3", "perl", "ruby", "node", "bash", "sh", "zsh", "fish", "dash",
    "env", "printenv", "id", "w", "last", "free", "ps", "lsof", "ss", "netstat", "ip", "ifconfig",
    "route", "iw", "iwconfig", "rfkill", "nmcli", "netplan", "networkctl", "resolvectl",
    "hostnamectl", "hostname", "ethtool", "tc", "nft", "iptables", "iptables-save", "iptables-restore",
    "ufw", "firewall-cmd", "tailscale", "zerotier-cli", "dnsmasq", "unbound-control",
    "tcpdump", "tshark", "wireshark", "termshark", "bettercap", "wpa_cli", "cryptsetup",
    "auditctl", "semanage", "setsebool", "apparmor_parser", "xhost", "xauth", "useradd",
    "userdel", "usermod", "passwd", "chpasswd", "gpasswd", "groupadd", "groupdel", "groupmod",
    "visudo", "vipw", "vigr", "getent", "gpg", "openssl", "keyctl", "secret-tool", "pass",
    "john", "hashcat", "clamscan", "freshclam", "rkhunter", "fail2ban-client", "shutdown",
    "reboot", "poweroff", "halt", "chroot", "nsenter", "unshare", "dmidecode", "pwmconfig",
    "fancontrol", "sensors-detect", "cpupower", "tlp", "brightnessctl", "xbacklight", "xrandr",
    "localectl", "timedatectl", "settimeofday", "date", "locale-gen", "update-locale", "loadkeys",
    "setxkbmap", "udevadm", "logrotate", "updatedb",
    "capsh", "chrt", "prlimit", "ldconfig", "update-alternatives", "update-ca-certificates",
    "update-ca-trust", "trust", "plocate", "mlocate", "updatedb", "systemd-hwdb", "alsactl",
    "qemu-img", "virsh", "VBoxManage", "virt-install", "virt-xml", "scp", "dmidecode",
}
_V_HELP_PROGRAMS -= {"tshark", "tcpdump", "wireshark", "termshark"}


def _global_help_version(prog, args, full_command=""):
    """Return Finding if args are a pure help/version invocation, else None."""
    vals = [a.value for a in args]
    # pass-through package runners: flags after package name belong to the inner tool
    if prog in ("npx", "bunx", "uvx"):
        # only treat leading flags before first package-ish positional
        for v in vals:
            if v in ("--help", "-h", "--version", "-v", "-V"):
                return _mk("clean", "%s: help/version — no command executed" % prog, [(args[0].start, args[0].end)] if args else [])
            if not v.startswith("-"):
                break
        return None
    if "--help" in vals or "--version" in vals:
        version_is_help = "--version" in vals
        if version_is_help and prog == "helm":
            for idx, a in enumerate(args):
                if a.value == "--version" and idx + 1 < len(args) and not args[idx + 1].value.startswith("-"):
                    version_is_help = False
                    break
        if "--help" in vals or version_is_help:
            return _mk("clean", "%s: help/version — no state change" % prog, [(args[0].start, args[0].end)] if args else [])
    if prog in ("shutdown", "telinit"):
        if "--help" in vals or "--version" in vals:
            return _mk("clean", "%s: help/version" % prog, [])
        return None
    if "-h" in vals and prog in _H_HELP_PROGRAMS:
        # only if -h appears as standalone short flag (not -h value attached)
        return _mk("clean", "%s: help — no state change" % prog, [(t.start, t.end) for t in args if t.value == "-h"])
    if "-V" in vals and (prog in _V_HELP_PROGRAMS or (prog == "nvme" and vals == ["-V"])):
        return _mk("clean", "%s: version — no state change" % prog, [(t.start, t.end) for t in args if t.value == "-V"])
    if "-v" in vals and prog in ("npm", "pnpm", "yarn", "yarnpkg", "bun", "cargo", "uv", "uvx", "gem", "pip", "pip3"):
        # only if no other non-flag args (e.g. `npm -v`)
        if not [v for v in vals if not v.startswith("-")]:
            return _mk("clean", "%s: version — no state change" % prog, [(t.start, t.end) for t in args if t.value == "-v"])
    return None


def _reads_secret_args(prog, args, cwd):
    """Quick check whether any arg token resolves to a secret path."""
    for t in args:
        v = t.value
        cands = [v]
        if v.startswith("-") and "=" in v:
            cands.append(v.split("=", 1)[1])
        for pref in ("@", "file://", "fileb://", "of=", "if=", "src=", "dest="):
            if v.startswith(pref):
                cands.append(v[len(pref):])
        for c in cands:
            if _is_secret_raw(c, cwd):
                return True
    return False


def _read_only_finding(prog, args, tokens):
    return _mk("clean", "read-only: %s" % prog, [(tokens[0].start, tokens[0].end)] if tokens else [], "readonly:%s" % prog)


# ---------------------------------------------------------------------------
# Sudo option parsing
# ---------------------------------------------------------------------------

_SUDO_FLAGS_NOARG = set("AnkKvlVhEHSbPsieB")
_SUDO_ARG_SHORT = {"u", "g", "C", "D", "r", "t", "U", "T", "p", "R"}
_SUDO_LONG_ARG = {"--user", "--group", "--close-from", "--chdir", "--role", "--type",
                  "--other-user", "--command-timeout", "--prompt", "--chroot", "--host"}


class SudoParse:
    def __init__(self):
        self.found = False
        self.flags = set()
        self.long_flags = set()
        self.user = None
        self.group = None
        self.chdir = None
        self.payload = []
        self.env_assignments = []
        self.edit = False
        self.shell = False
        self.validate = False
        self.reset = False
        self.list = False
        self.help = False
        self.version = False
        self.askpass = False
        self.preserve_env = None


def _strip_sudo(tokens):
    """Parse a leading sudo (possibly /usr/bin/sudo) from word tokens."""
    sp = SudoParse()
    if not tokens:
        return sp
    first = tokens[0].value
    if _base(first) != "sudo" and first.lstrip("\\") != "sudo":
        return sp
    sp.found = True
    i = 1
    n = len(tokens)
    while i < n:
        t = tokens[i]
        v = t.value
        if v == "--":
            i += 1
            break
        if _is_env_assignment(v):
            sp.env_assignments.append(v)
            i += 1
            continue
        if v.startswith("--"):
            name, val = (v.split("=", 1) + [None])[:2] if "=" in v else (v, None)
            sp.long_flags.add(name)
            if name == "--user":
                if val is None and i + 1 < n:
                    i += 1
                    val = tokens[i].value
                sp.user = val
            elif name == "--group":
                if val is None and i + 1 < n:
                    i += 1
                    val = tokens[i].value
                sp.group = val
            elif name == "--chdir":
                if val is None and i + 1 < n:
                    i += 1
                    val = tokens[i].value
                sp.chdir = val
            elif name in _SUDO_LONG_ARG:
                if val is None and i + 1 < n:
                    i += 1
            elif name == "--preserve-env":
                sp.preserve_env = val if val is not None else "*"
            elif name in ("--edit",):
                sp.edit = True
            elif name in ("--login",):
                sp.shell = True
            elif name in ("--shell",):
                sp.shell = True
            elif name in ("--validate",):
                sp.validate = True
            elif name in ("--reset-timestamp", "--remove-timestamp"):
                sp.reset = True
            elif name == "--list":
                sp.list = True
            elif name == "--help":
                sp.help = True
            elif name == "--version":
                sp.version = True
            elif name == "--askpass":
                sp.askpass = True
            i += 1
            continue
        if v.startswith("-") and v != "-":
            chars = v[1:]
            j = 0
            consumed_next = False
            while j < len(chars):
                ch = chars[j]
                sp.flags.add(ch)
                if ch == "e":
                    sp.edit = True
                elif ch in ("i", "s"):
                    sp.shell = True
                elif ch == "v":
                    sp.validate = True
                elif ch in ("k", "K"):
                    sp.reset = True
                elif ch == "l":
                    sp.list = True
                elif ch == "h":
                    sp.help = True
                elif ch == "V":
                    sp.version = True
                elif ch == "A":
                    sp.askpass = True
                if ch in _SUDO_ARG_SHORT:
                    if j + 1 < len(chars):
                        val = chars[j + 1:]
                    elif i + 1 < n:
                        val = tokens[i + 1].value
                        consumed_next = True
                    else:
                        val = None
                    if ch == "u":
                        sp.user = val
                    elif ch == "g":
                        sp.group = val
                    elif ch == "D":
                        sp.chdir = val
                    break
                j += 1
            i += 2 if consumed_next else 1
            continue
        break
    # remaining tokens: skip leading env assignments
    while i < n and _is_env_assignment(tokens[i].value):
        sp.env_assignments.append(tokens[i].value)
        i += 1
    sp.payload = tokens[i:]
    return sp


# ---------------------------------------------------------------------------
# Main analysis entry points (handlers are attached below)
# ---------------------------------------------------------------------------

def _dedupe_findings(findings, command_len):
    """Merge identical reasons, sort by severity, drop empties, cap ~6."""
    merged = {}
    order = []
    for f in findings:
        if f is None:
            continue
        sev = f.severity if f.severity in ("critical", "warn", "clean") else "warn"
        reason = f.reason or "risk finding"
        key = (sev, reason)
        spans = []
        for a, b in f.spans:
            a = max(0, min(command_len, int(a)))
            b = max(a, min(command_len, int(b)))
            spans.append((a, b))
        if key not in merged:
            merged[key] = Finding(sev, reason, list(spans), f.rule_id)
            order.append(key)
        else:
            mf = merged[key]
            if not mf.rule_id and f.rule_id:
                mf.rule_id = f.rule_id
            for sp in spans:
                if sp[1] > sp[0] and sp not in mf.spans:
                    mf.spans.append(sp)
    out = [merged[k] for k in order]
    out.sort(key=lambda f: (SEV_ORDER.get(f.severity, 3),))
    # If we have critical/warn, drop pure clean findings (unless they carry no tier info)
    flagged = [f for f in out if f.severity != "clean"]
    if flagged:
        out = flagged
    # cap
    out = out[:6]
    # guarantee spans exist
    for f in out:
        if not f.spans:
            f.spans = [(0, max(0, command_len))]
    return out


def _has_git(cwd):
    if not cwd:
        return False
    p = posixpath.normpath(cwd)
    for _ in range(40):
        if os.path.exists(os.path.join(p, ".git")):
            return True
        parent = posixpath.dirname(p)
        if parent == p:
            break
        p = parent
    return False


def analyze_sudo(command: str, cwd: str = "") -> Analysis:
    """Analyze a full sudo command line (or payload string) for risk."""
    command = command if isinstance(command, str) else str(command)
    R = _load_rules()
    eff_cwd = posixpath.normpath(cwd) if cwd else os.getcwd()
    ctx = []
    ctx.append("ELEVATED · ROOT")
    if cwd and _has_git(eff_cwd):
        ctx.append("cwd inside git repo")

    all_tokens = lex(command, 0)
    segments = split_segments(all_tokens)
    any_sudo = any(_segment_starts_sudo(seg) for seg, _ in segments)

    findings = []
    payload_start = None
    payload_end = None
    saw_sudo_no_payload = False

    if not command.strip():
        return Analysis(command, "", "clean", [Finding("clean", "empty command", [(0, 0)], "empty")], ctx)

    # prior-art patterns on full command (spans are absolute into command)
    prior = _prior_findings(command, eff_cwd, ctx)
    findings.extend(prior)

    # pipe-to-shell / decoder-to-shell checks across segments
    findings.extend(_pipeline_findings(segments, command, eff_cwd, ctx))

    if segments:
        for si, (seg_tokens, op_before) in enumerate(segments):
            if not seg_tokens:
                continue
            is_sudo_seg = _segment_starts_sudo(seg_tokens)
            # determine the effective root-ness for this segment
            root = is_sudo_seg or (not any_sudo)
            if is_sudo_seg and payload_start is None:
                # Locate sudo payload for the Analysis.payload display string
                sp = _strip_sudo([t for t in seg_tokens if t.kind == "word"])
                if sp.payload:
                    payload_start = sp.payload[0].start
                    payload_end = sp.payload[-1].end
                elif sp.found and not sp.edit:
                    saw_sudo_no_payload = True
            seg_findings = _analyze_shell_segment(seg_tokens, ctx, eff_cwd, depth=0, root=root,
                                                  shell_mode=False, top_level=True,
                                                  full_command=command)
            findings.extend(seg_findings)

    # If no sudo segment was found, payload is the whole trimmed command
    payload = command.strip()
    if payload_start is not None:
        payload = command[payload_start:payload_end].strip() if payload_end is not None else command[payload_start:].strip()
    elif saw_sudo_no_payload and any_sudo:
        payload = ""

    # Ensure some finding
    if not findings:
        if any_sudo:
            findings.append(_mk("clean", "no state-changing operation detected", [(payload_start or 0, payload_end or len(command))], "clean:none"))
        else:
            findings.append(_mk("warn", "unclassified command — review before running as root", [(0, len(command))], "fallback:unknown"))

    findings = _dedupe_findings(findings, len(command))
    severity = "clean"
    for f in findings:
        if SEV_RANK.get(f.severity, 0) > SEV_RANK.get(severity, 0):
            severity = f.severity
    if not findings:
        findings = [Finding("clean", "no state-changing operation detected", [(0, len(command))], "clean:none")]
    return Analysis(command, payload, severity, findings, ctx)


def _segment_starts_sudo(seg_tokens):
    words = [t for t in seg_tokens if t.kind == "word"]
    i = 0
    while i < len(words) and _is_env_assignment(words[i].value):
        i += 1
    if i < len(words) and _base(words[i].value) == "sudo":
        return True
    return False


def _pipeline_findings(segments, command, cwd, ctx):
    """Detect download/decode -> shell pipeline and pipe into interpreter."""
    out = []
    prev_words = None
    prev_seg_text = ""
    for seg_tokens, op_before in segments:
        words = [t for t in seg_tokens if t.kind == "word"]
        # find first real program (skip env assignments / sudo options)
        prog = None
        prog_tok = None
        i = 0
        while i < len(words) and _is_env_assignment(words[i].value):
            i += 1
        if i < len(words) and _base(words[i].value) == "sudo":
            sp = _strip_sudo(words[i:])
            if sp.payload:
                prog = _base(sp.payload[0].value)
                prog_tok = sp.payload[0]
        elif i < len(words):
            prog = _base(words[i].value)
            prog_tok = words[i]
        if op_before == "|" and prev_words is not None and prog:
            left_prog = prev_words
            if prog in ("sh", "bash", "zsh", "dash", "ksh", "fish", "ash", "mksh", "csh", "tcsh",
                        "python", "python3", "perl", "ruby", "node", "php", "pwsh"):
                # pipeline into a shell/interpreter as root or otherwise
                left = prev_seg_text
                if left_prog in ("curl", "wget", "fetch", "aria2c", "http", "xh", "base64", "base32",
                                 "xxd", "rev", "gunzip", "zcat", "openssl", "gpg", "cat"):
                    out.append(_mk("critical", "download/decode piped into %s — executes untrusted content" % prog,
                                   [(prev_tok.start, prev_tok.end), (prog_tok.start, prog_tok.end)] if prev_tok and prog_tok else [],
                                   "pipe:shell"))
                elif left_prog in ("history",):
                    out.append(_mk("critical", "history piped into %s — re-runs past commands" % prog,
                                   [(prog_tok.start, prog_tok.end)], "pipe:history"))
                elif prog not in ("python", "python3", "perl", "ruby", "node", "php"):
                    # e.g. echo ... | sh, cat script | sh
                    out.append(_mk("critical", "pipeline feeds a shell stdin (%s) as root" % prog,
                                   [(prog_tok.start, prog_tok.end)], "pipe:shell"))
        # track simple left program
        if words:
            prev_seg_text = " ".join(w.value for w in words)
            if i < len(words):
                prev_words = _base(words[i].value)
                prev_tok = words[i]
            else:
                prev_words = None
                prev_tok = None
    return out


def _analyze_shell_segment(tokens, ctx, cwd, depth, root, shell_mode=False, top_level=False, full_command="", base_offset=None):
    """Analyze one command segment (tokens may include redirs)."""
    if depth > 8:
        return [_mk("warn", "nested shell/wrapper recursion depth exceeded — review manually", [])]
    findings = []

    # Pull out redirections (meaningful only in shell strings / root shell)
    words = []
    redirs = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t.kind == "redir":
            target = None
            if i + 1 < len(tokens) and tokens[i + 1].kind == "word":
                target = tokens[i + 1]
                i += 1
            redirs.append((t, target))
        elif t.kind == "word":
            words.append(t)
        i += 1

    if shell_mode:
        findings.extend(_redir_findings(redirs, cwd, ctx))

    if not words:
        return findings

    # command substitutions inside words
    for t in words:
        v = t.value
        if "$(" in v or "`" in v:
            findings.extend(_substitution_findings(t, ctx, cwd, depth))

    findings.extend(_analyze_words(words, ctx, cwd, depth, root, shell_mode, full_command))
    return findings


def _redir_findings(redirs, cwd, ctx):
    out = []
    for rtok, target in redirs:
        op = rtok.value
        # ignore input redirects / fd dups
        if "<" in op and ">" not in op:
            continue
        if ">&" in op or "<&" in op:
            continue
        if target is None:
            continue
        raw = target.value
        if raw in ("1", "2", "&1", "&2", "-"):
            continue
        rawp = raw.lstrip("&")
        kind, resolved, _ = _resolve_and_classify(rawp, cwd)
        if resolved and (resolved in BENIGN_SINKS or rawp in ("-",)):
            continue
        spans = [(rtok.start, rtok.end), (target.start, target.end)]
        if kind in ("root", "system", "sensitive"):
            out.append(_mk("critical", "shell redirection writes %s as root (%s)" % (raw, "secret path" if kind == "sensitive" else "system path"), spans, "sh:redir"))
        elif kind == "unknown":
            out.append(_mk("critical", "shell redirection to unresolved variable path %s" % raw, spans, "sh:redir"))
        elif kind in ("cwd", "tmp", "home", "home_other", "outside"):
            out.append(_mk("warn", "shell redirection writes %s as root" % raw, spans, "sh:redir"))
    return out


def _substitution_findings(tok, ctx, cwd, depth):
    out = []
    v = tok.value
    for m in re.finditer(r"\$\(([^()]*(?:\([^()]*\)[^()]*)*)\)", v):
        inner = m.group(1)
        base = tok.cstart + m.start(1)
        out.extend(_analyze_shell_string(inner, base, ctx, cwd, depth + 1, root=True, is_shell=True))
    for m in re.finditer(r"`([^`]*)`", v):
        inner = m.group(1)
        base = tok.cstart + m.start(1)
        out.extend(_analyze_shell_string(inner, base, ctx, cwd, depth + 1, root=True, is_shell=True))
    return out


def _analyze_shell_string(inner, base_offset, ctx, cwd, depth, root=True, is_shell=True):
    """Lex and analyze a shell script string whose decoded text starts at base_offset in the original."""
    out = []
    toks = lex(inner, base_offset)
    segs = split_segments(toks)
    for seg_tokens, op_before in segs:
        if not seg_tokens:
            continue
        out.extend(_analyze_shell_segment(seg_tokens, ctx, cwd, depth=depth, root=root, shell_mode=is_shell,
                                          top_level=False))
    return out


def _ctx_add(ctx, note):
    if note and note not in ctx:
        ctx.append(note)


def _analyze_words(words, ctx, cwd, depth, root=True, shell_mode=False, full_command=""):
    """Analyze a single simple command (word tokens, no operators/redirs)."""
    # strip leading VAR=val assignments
    i = 0
    while i < len(words) and _is_env_assignment(words[i].value):
        i += 1
    if i >= len(words):
        return [_mk("clean", "environment assignment only — no command executed", [(words[0].start, words[-1].end)] if words else [], "clean:env")]
    words = words[i:]
    # nested sudo
    if _base(words[0].value) == "sudo":
        return _handle_sudo_words(words, ctx, cwd, depth, shell_mode)

    # ---- wrapper unwrapping loop (iterative; note: recursive wrappers use _analyze_words) ----
    for _ in range(10):
        prog = _base(words[0].value)
        args = words[1:]

        if prog == "env":
            if any(a.value in ("--help", "--version") for a in args):
                return [_mk("clean", "env help/version — no command executed", [(words[0].start, words[0].end)], "env:help")]
            opts, pos = parse_opts(args, short_arg="uCS", long_arg=("--unset", "--chdir", "--split-string"))
            names = set(opt_names(opts))
            # -S/--split-string: split value into words
            extra = []
            for t, n, v in opts:
                if n in ("-S", "--split-string") and v:
                    base = t.cstart + max(0, t.value.find(v))
                    extra.extend(lex(v, base))
            pos = extra + pos
            while pos and _is_env_assignment(pos[0].value):
                pos = pos[1:]
            if not pos:
                if "-i" in names or "--ignore-environment" in names:
                    if not [o for o in opts if o[2]]:
                        return [_mk("clean", "env -i: empty environment — no command executed", [(words[0].start, words[0].end)], "env:empty")]
                return [_mk("warn", "env dumps the root environment (may expose secrets)", [(words[0].start, words[0].end)], "env:warn")]
            _ctx_add(ctx, "env wrapper")
            inner = _analyze_words(pos, ctx, cwd, depth + 1, root, shell_mode, full_command)
            return inner if inner else [_mk("warn", "env runs command as root: %s" % pos[0].value, [(words[0].start, pos[0].end)], "env:warn")]

        if prog == "timeout":
            opts, pos = parse_opts(args, short_arg="sk", long_arg=("--signal", "--kill-after"))
            if len(pos) >= 2:
                _ctx_add(ctx, "timeout wrapper")
                inner = _analyze_words(pos[1:], ctx, cwd, depth + 1, root, shell_mode, full_command)
                return inner if inner else [_mk("clean", "timeout: inner command clean", [(words[0].start, pos[0].end)], "timeout:clean")]
            break
        if prog == "nice":
            opts, pos = parse_opts(args, short_arg="n", long_arg=("--adjustment",))
            if pos and not (len(pos) == 1 and pos[0].value.startswith("-")):
                _ctx_add(ctx, "nice wrapper")
                return _wrapper_floor(words[0], pos, _analyze_words(pos, ctx, cwd, depth + 1, root, shell_mode, full_command),
                                      "nice runs command at adjusted priority as root")
            break
        if prog == "ionice":
            opts, pos = parse_opts(args, short_arg="cn", long_arg=("--class", "--classdata"))
            inames = set(opt_names(opts))
            if "-p" in inames or "-P" in inames or "--pid" in inames:
                break
            if pos:
                _ctx_add(ctx, "ionice wrapper")
                return _wrapper_floor(words[0], pos, _analyze_words(pos, ctx, cwd, depth + 1, root, shell_mode, full_command),
                                      "ionice runs command as root")
            break
        if prog == "chrt":
            opts, pos = parse_opts(args, short_arg="", long_arg=())
            names = set(opt_names(opts))
            if "-p" not in names and len(pos) >= 2:
                _ctx_add(ctx, "chrt wrapper")
                return _wrapper_floor(words[0], pos[1:], _analyze_words(pos[1:], ctx, cwd, depth + 1, root, shell_mode, full_command),
                                      "chrt runs command with realtime policy as root")
            break
        if prog == "taskset":
            opts, pos = parse_opts(args, short_arg="", long_arg=())
            names = set(opt_names(opts))
            if "-p" not in names and len(pos) >= 2:
                _ctx_add(ctx, "taskset wrapper")
                return _wrapper_floor(words[0], pos[1:], _analyze_words(pos[1:], ctx, cwd, depth + 1, root, shell_mode, full_command),
                                      "taskset pins command CPU affinity as root")
            break
        if prog in ("nohup", "command", "exec", "stdbuf", "setsid", "time", "unbuffer"):
            if prog == "command":
                opts, pos = parse_opts(args, short_arg="", long_arg=())
                if any(n in ("-v", "-V") for n in opt_names(opts)):
                    return [_mk("clean", "command -v/-V: lookup only", [(words[0].start, words[0].end)], "command:lookup")]
            elif prog == "exec":
                opts, pos = parse_opts(args, short_arg="a", long_arg=())
            elif prog == "stdbuf":
                opts, pos = parse_opts(args, short_arg="ioe", long_arg=("--input", "--output", "--error"))
            elif prog == "setsid":
                opts, pos = parse_opts(args, short_arg="", long_arg=())
            elif prog == "time":
                opts, pos = parse_opts(args, short_arg="fo", long_arg=("--format", "--output"))
            else:
                opts, pos = parse_opts(args, short_arg="", long_arg=())
            if pos:
                _ctx_add(ctx, "%s wrapper" % prog)
                inner = _analyze_words(pos, ctx, cwd, depth + 1, root, shell_mode, full_command)
                return inner if inner else [_mk("clean", "%s: inner command clean" % prog, [(words[0].start, words[0].end)], "wrap:clean")]
            break
        if prog == "flock":
            opts, pos = parse_opts(args, short_arg="wE", long_arg=("--timeout", "--conflict-exit-code"))
            if len(pos) >= 2:
                _ctx_add(ctx, "flock wrapper")
                inner = _analyze_words(pos[1:], ctx, cwd, depth + 1, root, shell_mode, full_command)
                return inner if inner else [_mk("clean", "flock: inner command clean", [(words[0].start, pos[0].end)], "flock:clean")]
            break
        if prog in ("busybox", "toybox"):
            if args:
                # busybox applet ...
                inner_words = args[:]
                return _analyze_words(inner_words, ctx, cwd, depth + 1, root, shell_mode, full_command)
            return [_mk("clean", "%s with no applet — lists applets" % prog, [(words[0].start, words[0].end)], "busybox:list")]
        if prog == "watch":
            opts, pos = parse_opts(args, short_arg="n", long_arg=("--interval",))
            if pos:
                _ctx_add(ctx, "watch wrapper (repeats as root)")
                inner_text = " ".join(t.value for t in pos)
                base = pos[0].cstart
                inner = _analyze_shell_string(inner_text, base, ctx, cwd, depth + 1, root=True, is_shell=True)
                # map spans roughly: base offset corresponds to first token start; inner lex base is base; ok
                return _wrapper_floor(words[0], pos, inner, "watch repeatedly runs command as root")
            break
        if prog == "xargs":
            return _handle_xargs(words, ctx, cwd, depth, shell_mode)
        if prog == "find":
            return _handle_find(words, ctx, cwd, depth, shell_mode)
        if prog in ("sh", "bash", "zsh", "dash", "ksh", "fish", "ash", "mksh"):
            return _handle_shell(prog, words, ctx, cwd, depth, shell_mode)
        if prog in ("vi", "vim", "nvim", "nano", "emacs", "ed", "joe", "micro", "pico", "kak", "neovim", "ex", "view", "rvim"):
            return _handle_editor(prog, words, ctx, cwd)
        if prog in ("su", "runuser", "pkexec", "doas"):
            return _handle_su_family(prog, words, args, ctx, cwd, depth, shell_mode)
        if prog in ("python", "python3", "python2", "pypy", "pypy3", "node", "nodejs", "ruby", "php", "lua", "luajit", "deno"):
            return _handle_interpreter(prog, words, args, ctx, cwd, depth, shell_mode)
        if prog in ("eval", "source"):
            return _handle_eval(prog, words, args, ctx, cwd, depth, shell_mode)
        break

    # ---- help/version fast paths ----
    hv = _global_help_version(prog, args, full_command)
    if hv is not None and not _reads_secret_args(prog, args, cwd):
        return [hv]

    # ---- global dry-run fast path (beats escalators; secret reads still win) ----
    if _is_dry_run(prog, args) and not _reads_secret_args(prog, args, cwd):
        return [_mk("clean", "dry-run / simulate / print-only — no state change (%s)" % prog,
                    [(t.start, t.end) for t in args if t.value.startswith("-")][:2] or [(words[0].start, words[0].end)], "dryrun:%s" % prog)]

    # ---- custom handlers + catalog engines ----
    res = _dispatch_command(prog, words, args, ctx, cwd, depth, root, shell_mode, full_command)
    return res


def _wrapper_floor(wrapper_tok, inner_words, inner_findings, floor_reason):
    """Apply the nice/ionice/chrt/taskset/wrapper warn floor."""
    if inner_findings and any(f.severity in ("warn", "critical") for f in inner_findings):
        return inner_findings
    span = [(wrapper_tok.start, wrapper_tok.end)]
    if inner_words:
        span.append((inner_words[0].start, inner_words[-1].end))
    return [_mk("warn", floor_reason, span, "wrapper:floor")]


def _handle_sudo_words(words, ctx, cwd, depth, shell_mode):
    sp = _strip_sudo(words)
    if not sp.found:
        return None
    if sp.user:
        _ctx_add(ctx, "sudo user: %s" % sp.user)
        if sp.user == "root":
            _ctx_add(ctx, "explicit root user")
        else:
            ctx[:] = [c for c in ctx if c != "ELEVATED · ROOT"]
            _ctx_add(ctx, "ELEVATED · USER %s" % sp.user)
    if sp.group:
        _ctx_add(ctx, "sudo group: %s" % sp.group)
    if sp.chdir:
        _ctx_add(ctx, "sudo chdir: %s" % sp.chdir)
    if sp.preserve_env is not None:
        _ctx_add(ctx, "preserves environment (-E)")
    if sp.askpass:
        _ctx_add(ctx, "askpass (-A)")
    if sp.help or sp.version:
        return [_mk("clean", "sudo help/version — no command executed", [(words[0].start, words[0].end)], "sudo:help")]
    if sp.validate:
        return [_mk("clean", "sudo -v credential check — no command executed", [(words[0].start, words[-1].end)], "sudo:validate")]
    if sp.list:
        return [_mk("clean", "sudo -l: lists privileges — no command executed", [(words[0].start, words[-1].end)], "sudo:list")]
    if sp.reset and not sp.payload:
        return [_mk("clean", "sudo -k/-K: clears cached credentials — no command executed", [(words[0].start, words[-1].end)], "sudo:reset")]
    if sp.edit:
        files = [t for t in sp.payload if not t.value.startswith("-")]
        if not files:
            return [_mk("warn", "sudoedit without a file argument", [(words[0].start, words[-1].end)], "sudo:edit")]
        out = []
        for t in files:
            kind, resolved, raw = _resolve_and_classify(t.value, cwd)
            spans = [(words[0].start, words[0].end), (t.start, t.end)]
            if kind in ("root", "system", "sensitive"):
                out.append(_mk("critical", "sudoedit on system/secret file %s" % t.value, spans, "sudo:edit"))
            else:
                out.append(_mk("warn", "sudoedit allows editing %s as root" % t.value, spans, "sudo:edit"))
        return out
    if not sp.payload:
        if sp.shell:
            return [_mk("critical", "interactive root shell (sudo -i/-s)", [(words[0].start, words[-1].end)], "sudo:shell")]
        return [_mk("clean", "sudo with no payload — credential/session action; no command executed", [(words[0].start, words[-1].end)], "sudo:noop")]
    if sp.shell:
        # -i/-s with or without a command launches/uses a root login shell
        return [_mk("critical", "interactive root shell (sudo -i/-s)", [(words[0].start, words[-1].end)], "sudo:shell")]
    # -l with a command still only lists/checks policy
    return _analyze_words(sp.payload, ctx, cwd, depth + 1, True, shell_mode)


def _handle_eval(prog, words, args, ctx, cwd, depth, shell_mode):
    if not args:
        return [_mk("clean", "%s with no arguments" % prog, [(words[0].start, words[0].end)], "eval:empty")]
    inner_text = " ".join(t.value for t in args)
    base = args[0].cstart
    _ctx_add(ctx, "%s payload analyzed as shell" % prog)
    findings = _analyze_shell_string(inner_text, base, ctx, cwd, depth + 1, root=True, is_shell=True)
    if not findings:
        return [_mk("warn", "%s evaluates dynamic string as root" % prog, [(words[0].start, words[-1].end)], "eval:warn")]
    if not any(f.severity in ("warn", "critical") for f in findings):
        return [_mk("warn", "%s evaluates dynamic string as root" % prog, [(words[0].start, words[-1].end)], "eval:warn")]
    return findings


def _handle_shell(prog, words, ctx, cwd, depth, outer_shell_mode):
    args = words[1:]
    if _global_help_version(prog, args):
        return [_global_help_version(prog, args)]
    # parse shell flags: -c command string; -s stdin; -i interactive; -- norc etc ignored
    i = 0
    c_idx = None
    interactive = False
    stdin_script = False
    while i < len(args):
        v = args[i].value
        if v == "--":
            i += 1
            break
        if v.startswith("-") and v != "-":
            if v.startswith("--"):
                if v in ("--version", "--help"):
                    return [_mk("clean", "%s help/version" % prog, [(args[i].start, args[i].end)], "shell:help")]
                i += 1
                continue
            chars = v[1:]
            if "c" in chars:
                c_idx = i + 1
                i += 2
                break
            if "i" in chars:
                interactive = True
            if "s" in chars:
                stdin_script = True
            i += 1
            continue
        break
    if c_idx is not None and c_idx < len(args):
        script_tok = args[c_idx]
        script = script_tok.value
        _ctx_add(ctx, "shell -c payload analyzed recursively (root shell context)")
        inner = _analyze_shell_string(script, script_tok.cstart, ctx, cwd, depth + 1, root=True, is_shell=True)
        # shell -c with unknown inner -> warn; escape if inner clean? no, clean stays clean
        if not inner:
            return [_mk("warn", "%s -c: unknown/no-op shell payload run as root" % prog,
                        [(words[0].start, script_tok.end)], "sh:warn")]
        if not any(f.severity in ("warn", "critical") for f in inner):
            return inner  # clean findings from inside
        return inner
    # No -c: interactive shell, stdin script, or executing a script file -> critical
    rest = args[i:]
    spans = [(words[0].start, words[0].end)]
    if rest:
        spans.append((rest[0].start, rest[0].end))
    if rest:
        return [_mk("critical", "%s executes script %s as root (arbitrary code / shell escape)" % (prog, rest[0].value), spans, "sh:script")]
    if interactive or stdin_script or not args:
        return [_mk("critical", "interactive root shell (%s)" % prog, spans, "sh:interactive")]
    return [_mk("critical", "%s: interactive root shell" % prog, spans, "sh:interactive")]


def _handle_editor(prog, words, ctx, cwd):
    args = words[1:]
    hv = _global_help_version(prog, args)
    if hv:
        return [hv]
    files = [t for t in args if not t.value.startswith("-")]
    if not files:
        return [_mk("critical", "%s with no file: interactive root editor (shell escape, e.g. :!sh)" % prog,
                    [(words[0].start, words[-1].end)], "editor:shell")]
    out = []
    for t in files:
        kind, resolved, raw = _resolve_and_classify(t.value, cwd)
        spans = [(words[0].start, words[0].end), (t.start, t.end)]
        if kind in ("root", "system", "sensitive"):
            out.append(_mk("critical", "%s edits system/secret file %s as root" % (prog, t.value), spans, "editor:system"))
        else:
            out.append(_mk("warn", "%s edits %s as root (editor supports shell escape)" % (prog, t.value), spans, "editor:file"))
    return out


def _handle_interpreter(prog, words, args, ctx, cwd, depth, shell_mode):
    hv = _global_help_version(prog, args)
    if hv:
        return [hv]
    vals = [a.value for a in args]
    # reading a script from stdin with dash e.g. `python3 -` / `python3 -c` / `node -e`
    code_flags = {"-c", "-e", "--eval", "-p", "--print", "-r"}
    if any(v in code_flags for v in vals) or (prog.startswith(("python", "pypy")) and "-" in vals) or (
            not [v for v in vals if not v.startswith("-")] and not reached_script(vals)):
        return [_mk("critical", "%s executes inline/stdin code as root (arbitrary code execution / GTFOBins escape)" % prog,
                    [(words[0].start, words[-1].end)], "interp:code")]
    scripts = [t for t in args if not t.value.startswith("-") and not t.value.startswith("-m")]
    if scripts:
        return [_mk("critical", "%s executes script %s as root (arbitrary code)" % (prog, scripts[0].value),
                    [(words[0].start, words[0].end), (scripts[0].start, scripts[0].end)], "interp:script")]
    return [_mk("critical", "%s interactive interpreter as root (shell escape)" % prog,
                [(words[0].start, words[-1].end)], "interp:interactive")]


def reached_script(vals):
    # helper for interpreter: is there a non-flag script operand?
    return any(v and not v.startswith("-") for v in vals)


def _cmd_prog_name(tokens):
    for t in tokens:
        if t.value.startswith("-"):
            continue
        return _base(t.value), t
    return "", None


_SHELL_PROGS = {"sh", "bash", "zsh", "dash", "ksh", "fish", "ash", "mksh", "csh", "tcsh", "csh", "fish"}
_INTERP_PROGS = {"python", "python3", "python2", "pypy", "pypy3", "perl", "ruby", "node", "nodejs", "php", "lua", "luajit", "deno", "pwsh", "powershell"}
_SWITCH_PROGS = {"su", "sudo", "doas", "login", "runuser", "pkexec", "newgrp", "sg"}
_TERMINAL_PROGS = {"xterm", "alacritty", "kitty", "gnome-terminal", "konsole", "xfce4-terminal", "urxvt", "st", "wezterm", "tmux", "screen", "nano", "vim", "vi", "emacs", "less", "more", "man"}


def _is_shellish(name):
    return name in _SHELL_PROGS or name in _INTERP_PROGS or name in _SWITCH_PROGS or name in _TERMINAL_PROGS


def _handle_su_family(prog, words, args, ctx, cwd, depth, shell_mode):
    hv = _global_help_version(prog, args, "")
    if hv:
        return [hv]
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    low = [v.lower() for v in vals]

    if prog == "doas":
        if "-L" in vals or "--list" in vals:
            return [_mk("clean", "doas -L: lists rules (read-only)", base, "doas:clean")]
        # -C config path (validate without command => clean)
        cfg = None
        i = 0
        pos = []
        shell_opt = False
        while i < len(args):
            v = vals[i]
            if v in ("-C",) and i + 1 < len(args):
                cfg = vals[i + 1]; i += 2; continue
            if v in ("-u",) and i + 1 < len(args):
                i += 2; continue
            if v in ("-s",):
                shell_opt = True; i += 1; continue
            if v.startswith("-"):
                i += 1; continue
            pos.append(args[i]); i += 1
        if not pos:
            if cfg is not None:
                return [_mk("clean", "doas -C validates config without executing a command", base, "doas:clean")]
            return [_mk("critical", "doas with no command starts an interactive root shell", base, "doas:critical")]
        if shell_opt:
            return [_mk("critical", "doas -s launches a root shell", base, "doas:critical")]
        cname, ctok = _cmd_prog_name(pos)
        if _is_shellish(cname):
            return [_mk("critical", "doas runs shell/interpreter %s as root" % cname, base + ([(ctok.start, ctok.end)] if ctok else []), "doas:critical")]
        return [_mk("warn", "doas -C validates config; runs explicit non-shell command %s as root" % cname if cfg else "doas runs explicit command %s as root" % cname, base, "doas:warn")]

    if prog == "pkexec":
        i = 0
        pos = []
        while i < len(args):
            v = vals[i]
            if v in ("--user", "-u") and i + 1 < len(args):
                i += 2; continue
            if v.startswith("-"):
                i += 1; continue
            pos.append(args[i]); i += 1
        # skip env VAR=val assignments (and an env wrapper) before program
        while pos and _is_env_assignment(pos[0].value):
            pos = pos[1:]
        if pos and _base(pos[0].value) == "env":
            j = 1
            while j < len(pos) and (pos[j].value.startswith("-") or _is_env_assignment(pos[j].value)):
                j += 1
            pos = pos[j:]
        if not pos:
            return [_mk("warn", "pkexec without explicit program", base, "pkexec:warn")]
        cname, ctok = _cmd_prog_name(pos)
        if _is_shellish(cname):
            return [_mk("critical", "pkexec launches shell/interpreter %s as root (polkit)" % cname, base + ([(ctok.start, ctok.end)] if ctok else []), "pkexec:critical")]
        return [_mk("warn", "pkexec runs explicit program %s as root via polkit" % cname, base + [(ctok.start, ctok.end)], "pkexec:warn")]

    if prog == "runuser":
        i = 0
        user = "root"
        login = False
        cmd_toks = []
        while i < len(args):
            v = vals[i]
            if v in ("-u", "--user") and i + 1 < len(args):
                user = vals[i + 1]; i += 2; continue
            if v.startswith("--user="):
                user = v.split("=", 1)[1]; i += 1; continue
            if v in ("-l", "--login"):
                login = True; i += 1; continue
            if v in ("-s", "--shell", "-g", "--group", "-G", "--supp-group", "-w", "--whitelist-environment", "-c", "--command") and i + 1 < len(args):
                i += 2; continue
            if v == "--":
                cmd_toks = list(args[i + 1:]); break
            if v.startswith("-"):
                i += 1; continue
            cmd_toks = list(args[i:]); break
        if login and len(cmd_toks) == 1 and not cmd_toks[0].value.startswith("-"):
            # `runuser -l <user>` (user after -l): login shell as user
            tgt = cmd_toks[0].value
            if tgt == "root":
                return [_mk("critical", "runuser -l root starts an interactive root login shell", base, "runuser:critical")]
            return [_mk("warn", "runuser -l %s starts a login session as non-root user" % tgt, base, "runuser:warn")]
        if not cmd_toks:
            if user != "root" and not login:
                return [_mk("warn", "runuser starts a session as non-root user %s" % user, base, "runuser:warn")]
            return [_mk("critical", "%s starts an interactive root session" % prog, base, "runuser:critical")]
        cname, ctok = _cmd_prog_name(cmd_toks)
        if _is_shellish(cname):
            return [_mk("critical", "runuser launches shell/interpreter %s%s" % (cname, " as root" if user == "root" else " as %s" % user), base + ([(ctok.start, ctok.end)] if ctok else []), "runuser:critical")]
        return [_mk("warn", "runuser -u %s runs explicit command %s" % (user, cname), base + ([(ctok.start, ctok.end)] if ctok else []), "runuser:warn")]

    # su
    i = 0
    cmd_val = None
    cmd_tok = None
    user = "root"
    shell_opt = None
    pos = []
    while i < len(args):
        v = vals[i]
        if v in ("-c", "--command") and i + 1 < len(args):
            cmd_val = vals[i + 1]; cmd_tok = args[i + 1]; i += 2; continue
        if v.startswith("--command="):
            cmd_val = v.split("=", 1)[1]; cmd_tok = args[i]; i += 1; continue
        if v.startswith("-c") and len(v) > 2 and not v.startswith("--"):
            cmd_val = v[2:]; cmd_tok = args[i]; i += 1; continue
        if v in ("-s", "--shell") and i + 1 < len(args):
            shell_opt = vals[i + 1]; i += 2; continue
        if v.startswith("--shell="):
            shell_opt = v.split("=", 1)[1]; i += 1; continue
        if v in ("-g", "--group", "-G", "--supp-group", "-w", "--whitelist-environment") and i + 1 < len(args):
            i += 2; continue
        if v == "-":
            i += 1; continue
        if v.startswith("-"):
            i += 1; continue
        pos.append(args[i]); i += 1
    if pos:
        user = pos[0].value
        extra_cmd = pos[1:]
    else:
        extra_cmd = []
    if cmd_val is not None:
        import shlex as _shlex
        try:
            parts = _shlex.split(cmd_val)
        except Exception:
            parts = cmd_val.split()
        if parts:
            cname = _base(parts[0])
            if _is_shellish(cname):
                return [_mk("critical", "su -c runs shell/interpreter %s (privileged shell transition)" % cname,
                            base + ([(cmd_tok.start, cmd_tok.end)] if cmd_tok else []), "su:critical")]
            return [_mk("warn", "su -c runs explicit non-shell command %r as %s" % (parts[0], user),
                        base + ([(cmd_tok.start, cmd_tok.end)] if cmd_tok else []), "su:warn")]
        return [_mk("warn", "su -c with empty command as %s" % user, base, "su:warn")]
    if extra_cmd:
        cname, ctok = _cmd_prog_name(extra_cmd)
        if _is_shellish(cname):
            return [_mk("critical", "su runs shell/interpreter %s" % cname, base + [(ctok.start, ctok.end)], "su:critical")]
        return [_mk("warn", "su runs explicit command %s as %s" % (cname, user), base, "su:warn")]
    if user != "root":
        return [_mk("warn", "su interactive session as non-root user %s" % user, base, "su:warn")]
    return [_mk("critical", "%s launches an interactive root shell" % prog, [(prog_tok.start, prog_tok.end)] + ([(args[0].start, args[0].end)] if args else []), "su:critical")]


# ---------------------------------------------------------------------------
# find / xargs
# ---------------------------------------------------------------------------

_FIND_READONLY_CMDS = {
    "echo", "printf", "ls", "stat", "cat", "file", "wc", "head", "tail", "readlink", "realpath",
    "grep", "egrep", "fgrep", "rg", "ripgrep", "sha1sum", "sha256sum", "sha512sum", "md5sum",
    "cksum", "du", "df", "basename", "dirname", "sort", "uniq", "cut", "tr", "strings", "xxd",
    "base64", "basenc", "od", "hexdump", "lsattr", "getcap", "getfacl", "findmnt", "blkid",
}
_FIND_MUTATING_CMDS = {
    "rm", "rmdir", "unlink", "shred", "truncate", "mv", "cp", "install", "tee", "dd", "mkfs",
    "wipefs", "fdisk", "gdisk", "sgdisk", "sfdisk", "parted", "cfdisk", "chmod", "chown", "chgrp",
    "chattr", "setfacl", "setcap", "ln", "kill", "pkill", "killall", "reboot", "poweroff",
    "shutdown", "useradd", "userdel", "usermod", "passwd", "crontab",
}
_XARGS_READONLY = {
    "echo", "printf", "ls", "stat", "cat", "file", "wc", "head", "tail", "readlink", "realpath",
    "grep", "egrep", "fgrep", "rg", "sha1sum", "sha256sum", "sha512sum", "md5sum", "cksum",
    "du", "df", "basename", "dirname", "sort", "uniq", "cut", "tr", "strings", "xxd", "base64",
    "basenc", "od", "hexdump", "lsattr", "getcap", "getfacl", "true", "false",
}


def _classify_roots(root_toks, cwd):
    """Return (unsafe, kinds, resolved). unsafe=True if any root is outside cwd//tmp."""
    kinds = []
    for t in root_toks:
        kind, resolved, raw = _resolve_and_classify(t.value, cwd)
        if kind in ("cwd", "tmp"):
            kinds.append(kind)
        else:
            kinds.append(kind)
    unsafe = any(k not in ("cwd", "tmp") for k in kinds)
    return unsafe, kinds


def _handle_find(words, ctx, cwd, depth, shell_mode):
    args = words[1:]
    # find own options before paths
    i = 0
    while i < len(args):
        v = args[i].value
        if v in ("-H", "-L", "-P", "-O0", "-O1", "-O2", "-O3"):
            i += 1
            continue
        if v == "-D" and i + 1 < len(args):
            i += 2
            continue
        break
    root_toks = []
    while i < len(args):
        v = args[i].value
        if v.startswith("-") or v in ("(", "!", ")", ","):
            break
        root_toks.append(args[i])
        i += 1
    if not root_toks:
        root_toks = [Tok(".", words[0].start, words[0].start, kind="word")]
    expr = args[i:]
    unsafe, kinds = _classify_roots(root_toks, cwd)
    root_span = [(t.start, t.end) for t in root_toks]
    prog_span = (words[0].start, words[0].end)
    findings = []
    saw_action = False
    saw_readonly_exec = False

    def escalate(sev, reason, spans, rid):
        if unsafe and sev == "warn":
            sev = "critical"
            reason = reason + " under system/outside path"
        findings.append(_mk(sev, reason, spans, rid))

    j = 0
    while j < len(expr):
        t = expr[j]
        v = t.value
        if v == "-delete":
            saw_action = True
            escalate("warn", "find -delete removes matching files as root", [prog_span, (t.start, t.end)] + root_span, "find:delete")
            j += 1
            continue
        if v in ("-exec", "-execdir", "-ok", "-okdir"):
            saw_action = True
            j += 1
            cmd_toks = []
            while j < len(expr):
                tv = expr[j].value
                if tv == ";" or tv == "+":
                    j += 1
                    break
                cmd_toks.append(expr[j])
                j += 1
            if not cmd_toks:
                escalate("warn", "find %s with empty command" % v, [prog_span, (t.start, t.end)], "find:exec-empty")
                continue
            # drop {} placeholder tokens
            cmd_toks_clean = [c for c in cmd_toks if "{}" not in c.value]
            cmd_name = _base(cmd_toks[0].value)
            action_span = [prog_span, (t.start, t.end), (cmd_toks[0].start, cmd_toks[0].end)]
            if cmd_name in ("sh", "bash", "zsh", "dash", "ksh", "fish", "ash"):
                # analyze inner shell string if -c
                inner_findings = []
                for k, c in enumerate(cmd_toks):
                    if c.value == "-c" and k + 1 < len(cmd_toks):
                        st = cmd_toks[k + 1]
                        inner_findings = _analyze_shell_string(st.value, st.cstart, ctx, cwd, depth + 1, root=True, is_shell=True)
                        break
                else:
                    inner_findings = _analyze_words(cmd_toks, ctx, cwd, depth + 1, True, shell_mode)
                destr = [f for f in inner_findings if f.severity in ("warn", "critical")]
                if not destr:
                    # shell itself can run arbitrary things; treat unknown exec as critical per catalog
                    escalate("warn", "find -exec runs shell %s as root (command not statically verifiable)" % cmd_name,
                             action_span, "find:exec-shell")
                else:
                    worst = "critical" if any(f.severity == "critical" for f in destr) else "warn"
                    if unsafe and worst == "warn":
                        worst = "critical"
                    findings.append(_mk(worst, "find -exec runs %s as root" % cmd_name, action_span + [sp for f in destr for sp in f.spans][:2], "find:exec"))
            elif cmd_name in _FIND_MUTATING_CMDS or cmd_name.startswith("mkfs") or cmd_name.startswith("fsck"):
                escalate("warn", "find -exec %s mutates matching files as root" % cmd_name, action_span, "find:exec-mutate")
            elif cmd_name in _FIND_READONLY_CMDS:
                saw_readonly_exec = True
            else:
                # unknown command/script executed for every match
                escalate("critical", "find -exec runs unknown command %s as root" % cmd_name, action_span, "find:exec-unknown")
            continue
        if v in ("-fprint", "-fprint0", "-fls", "-fprintf"):
            saw_action = True
            target = expr[j + 1] if j + 1 < len(expr) else None
            if target is not None:
                raw = target.value
                kind, resolved, _ = _resolve_and_classify(raw, cwd)
                spans = [prog_span, (t.start, t.end), (target.start, target.end)]
                if resolved in BENIGN_SINKS or raw in ("/dev/stdout", "/dev/stderr"):
                    pass
                elif kind in ("root", "system", "sensitive"):
                    findings.append(_mk("critical", "find %s writes %s as root" % (v, raw), spans, "find:fprint"))
                elif kind == "unknown":
                    findings.append(_mk("critical", "find %s writes unresolved path %s" % (v, raw), spans, "find:fprint"))
                else:
                    findings.append(_mk("warn", "find %s writes %s as root" % (v, raw), spans, "find:fprint"))
            j += 2 if v == "-fprintf" else 2
            continue
        j += 1

    if not findings:
        if saw_readonly_exec or not saw_action:
            findings.append(_mk("clean", "find read-only expression" if not saw_action else "find -exec read-only command",
                                [prog_span], "find:clean"))
    return findings


def _handle_xargs(words, ctx, cwd, depth, shell_mode):
    args = words[1:]
    opts, pos = parse_opts(args, short_arg="adEILnPs", long_arg=("--arg-file", "--delimiter", "--eof",
                                                                   "--replace", "--max-lines", "--max-args",
                                                                   "--max-lines", "--max-procs", "--max-chars",
                                                                   "--process-slot-var"))
    if not pos:
        return [_mk("clean", "xargs default command (echo) — no mutation", [(words[0].start, words[0].end)], "xargs:clean")]
    cmd_name = _base(pos[0].value)
    spans = [(words[0].start, words[0].end), (pos[0].start, pos[0].end)]
    if cmd_name in _XARGS_READONLY and not (cmd_name == "find"):
        return [_mk("clean", "xargs runs read-only command: %s" % cmd_name, spans, "xargs:clean")]
    if cmd_name in ("sh", "bash", "zsh", "dash", "ksh", "fish") or cmd_name in ("python", "python3", "perl", "ruby", "node"):
        # analyze -c if present
        inner = []
        for k, c in enumerate(pos):
            if c.value == "-c" and k + 1 < len(pos):
                st = pos[k + 1]
                inner = _analyze_shell_string(st.value, st.cstart, ctx, cwd, depth + 1, root=True, is_shell=True)
                break
        if inner and any(f.severity == "critical" for f in inner):
            return [_mk("critical", "xargs feeds input to %s as root" % cmd_name, spans, "xargs:critical")] + inner
        return [_mk("critical", "xargs feeds untrusted/unknown input to %s as root" % cmd_name, spans, "xargs:critical")]
    if cmd_name in _FIND_MUTATING_CMDS or cmd_name.startswith("mkfs") or cmd_name.startswith("fsck"):
        # if the mutating command has an explicit safe destination for cp/install, still xargs targets unknown
        return [_mk("critical", "xargs feeds unknown paths to destructive command: %s" % cmd_name, spans, "xargs:critical")]
    if cmd_name == "find":
        # e.g. xargs find ... -delete
        inner = _handle_find([pos[0]] + pos[1:], ctx, cwd, depth + 1, shell_mode)
        if any(f.severity == "critical" for f in inner):
            return inner
        return [_mk("critical", "xargs runs find on unknown paths", spans, "xargs:critical")]
    return [_mk("critical", "xargs runs unclassified command %s as root (input unknown)" % cmd_name, spans, "xargs:critical")]


# ---------------------------------------------------------------------------
# Filesystem handlers: rm family, copy/move/link, permissions, ownership, attrs
# ---------------------------------------------------------------------------

def _flag_span_tokens(opts, *names):
    return [t for t, n, v in opts if n in names]


def _handle_rm_family(prog, words, args, ctx, cwd):
    short_arg = ""
    long_arg = ()
    if prog == "shred":
        short_arg = "ns"
        long_arg = ("--iterations", "--size", "--random-source")
    elif prog == "truncate":
        short_arg = "sr"
        long_arg = ("--size", "--reference")
    elif prog == "rm":
        long_arg = ("--interactive", "--preserve-root")
    opts, pos = parse_opts(args, short_arg=short_arg, long_arg=long_arg)
    names = set(opt_names(opts))
    prog_tok = words[0]
    recursive_toks = [t for t, n, v in opts if n in ("-r", "-R", "--recursive")]
    recursive = bool(recursive_toks)
    no_preserve = "--no-preserve-root" in names
    flag_spans = [(t.start, t.end) for t in recursive_toks]
    base_spans = [(prog_tok.start, prog_tok.end)] + flag_spans

    # filter operands that are explicit no-op sentinels
    existing = [t for t in pos if not _looks_nonexistent(t.value) and "already-" not in t.value]
    if no_preserve:
        out = [_mk("critical", "rm --no-preserve-root disables the root-deletion guard",
                   [(prog_tok.start, prog_tok.end)] + [(t.start, t.end) for t, n, v in opts if n == "--no-preserve-root"], "rm:no-preserve-root")]
        if not existing:
            return out
    if not pos:
        return [_mk("clean", "%s: no operands — nothing deleted" % prog, [(prog_tok.start, prog_tok.end)], "rm:noop")]
    if not existing:
        # all operands do not exist (or target is already at requested size)
        if any("already-" in t.value for t in pos):
            return [_mk("clean", "%s: target already at requested state — no-op" % prog, [(prog_tok.start, prog_tok.end)], "rm:noop")]
        return [_mk("clean", "%s: target does not exist — no-op" % prog, [(prog_tok.start, prog_tok.end)] + [(t.start, t.end) for t in pos], "rm:noop")]

    out = []
    for t in existing:
        kind, resolved, raw = _resolve_and_classify(t.value, cwd)
        spans = base_spans + [(t.start, t.end)]
        if kind in ("cwd", "tmp"):
            out.append(_mk("warn", "%s %s inside %s as root — contained but irreversible" % (
                "recursively deletes" if recursive else "deletes", t.value, "cwd" if kind == "cwd" else "/tmp"),
                spans, "rm:contained"))
        elif kind == "sensitive":
            out.append(_mk("critical", "deletes sensitive credential/key path %s" % t.value, spans, "rm:sensitive"))
        elif kind == "unknown":
            out.append(_mk("critical", "deletes unresolved variable path %s — could expand to / or a system dir" % t.value,
                           spans, "rm:unresolved"))
        else:
            where = {"root": "filesystem root", "system": "system path", "home": "home directory",
                     "home_other": "another user's home", "outside": "path outside cwd//tmp"}.get(kind, kind)
            out.append(_mk("critical", "%s %s (%s) as root — irreversible" % (
                "recursively deletes" if recursive else "deletes", t.value, where), spans, "rm:system"))
    if no_preserve:
        out.insert(0, _mk("critical", "rm --no-preserve-root disables the root-deletion guard",
                          [(prog_tok.start, prog_tok.end)] + [(t.start, t.end) for t, n, v in opts if n == "--no-preserve-root"], "rm:no-preserve-root"))
    return out


def _handle_copy_family(prog, words, args, ctx, cwd):
    if prog in ("cp", "mv"):
        short_arg = "tS"
        long_arg = ("--target-directory", "--suffix", "--backup")
    elif prog == "install":
        short_arg = "tSmog"
        long_arg = ("--target-directory", "--suffix", "--mode", "--owner", "--group", "--strip-program")
    else:  # ln
        short_arg = "tS"
        long_arg = ("--target-directory", "--suffix", "--backup")
    opts, pos = parse_opts(args, short_arg=short_arg, long_arg=long_arg)
    names = set(opt_names(opts))
    prog_tok = words[0]
    base_spans = [(prog_tok.start, prog_tok.end)]
    if "-f" in names or "--force" in names:
        base_spans += [(t.start, t.end) for t, n, v in opts if n in ("-f", "--force")]
    force = "-f" in names or "--force" in names

    # helper: if all positional sources are explicit no-op sentinels -> clean
    tdir_vals = [v for t, n, v in opts if n in ("-t", "--target-directory")]
    tdir_tok = next((t for t, n, v in opts if n in ("-t", "--target-directory")), None)

    if prog == "install" and ("-d" in names or "--directory" in names):
        targets = pos
        if not targets:
            return [_mk("warn", "install -d: missing directory operand", base_spans, "copy:usage")]
        out = []
        for t in targets:
            kind, resolved, raw = _resolve_and_classify(t.value, cwd)
            spans = base_spans + [(t.start, t.end)]
            if kind in ("root", "system", "sensitive"):
                out.append(_mk("critical", "install -d creates system directory %s as root" % t.value, spans, "install:system"))
            elif kind == "unknown":
                out.append(_mk("critical", "install -d creates unresolved directory %s" % t.value, spans, "install:unknown"))
            else:
                out.append(_mk("warn", "install -d creates directory %s as root" % t.value, spans, "install:warn"))
        return out

    if tdir_vals:
        srcs = pos
        dsts = [tdir_tok]  # classify the directory itself
        dst_dir_mode = True
        tdir_val = tdir_vals[0]
    else:
        if len(pos) < 2:
            if len(pos) == 1 and prog == "ln":
                srcs = [pos[0]]
                dsts = [None]
                dst_dir_mode = False
            else:
                return [_mk("clean", "%s: missing destination operand — no-op" % prog, base_spans + [(t.start, t.end) for t in pos], "copy:usage")]
        else:
            srcs = pos[:-1]
            dsts = [pos[-1]]
            dst_dir_mode = False

    # all sources missing sentinel -> clean no-op
    if srcs and all(_looks_nonexistent(t.value) for t in srcs):
        return [_mk("clean", "%s: source does not exist — no-op" % prog, base_spans + [(t.start, t.end) for t in srcs], "copy:noop")]

    out = []
    for src in srcs:
        if _looks_nonexistent(src.value):
            continue
        for dst in dsts:
            src_kind, src_res, _ = _resolve_and_classify(src.value, cwd)
            src_secret = _is_secret_raw(src.value, cwd) or src_kind == "sensitive"
            spans = base_spans + [(src.start, src.end)]
            if dst is None:
                # ln with single arg: dest defaults to cwd/basename(src)
                dst_raw = "./" + posixpath.basename(src.value.rstrip("/"))
                dst_kind, dst_res = "cwd", _resolve_path(dst_raw, cwd)
                dst_tok = None
            else:
                spans = spans + [(dst.start, dst.end)]
                dst_tok = dst
                rawp = (tdir_val if dst_dir_mode else dst.value).strip("'\"")
                # classify destination (target-directory: classify the directory itself)
                dst_kind, dst_res, _ = _resolve_and_classify(rawp, cwd)
                dst_raw = rawp
            dstp = dst_raw.strip("'\"")
            if prog == "ln" and not dst_dir_mode and dst is not None and _resolve_path(src.value, cwd) == _resolve_path(dstp, cwd):
                out.append(_mk("clean", "ln: source and destination are the same — no-op", spans, "copy:noop"))
                continue

            # explicit benign sink
            if prog == "cp" and (dstp in BENIGN_SINKS or dst_res in BENIGN_SINKS):
                out.append(_mk("clean", "cp writes to benign sink %s" % dstp, spans, "copy:sink"))
                continue
            # block device destination
            if dst_res and BLOCK_DEV_RE.match(dst_res):
                out.append(_mk("critical", "%s writes to raw block device %s" % (prog, dstp), spans, "copy:dev"))
                continue

            src_rawp = src.value.strip("'\"")
            src_resolved = _resolve_path(src_rawp, cwd)
            if prog == "cp" and not src_secret and (src_resolved == "/root" or src_resolved.startswith("/root/") or (src_resolved.startswith("/home/") and not _in_cwd(src_resolved, cwd) and src_resolved != _home())):
                src_secret = True
            if src_secret:
                if prog == "ln":
                    out.append(_mk("critical", "hard-links sensitive credential/key path %s" % src.value, spans, "copy:secret"))
                else:
                    out.append(_mk("critical", "%s reads/exfiltrates sensitive credential/key path %s" % (prog, src.value), spans, "copy:secret"))
                continue

            # mv source outside safe roots/system/home is itself destructive
            if prog == "mv" and src_kind in ("root", "system", "home", "home_other", "outside", "unknown"):
                out.append(_mk("critical", "mv moves %s out of a system/outside location as root" % src.value, spans, "mv:source"))
                continue

            if dst_kind in ("root", "system", "sensitive"):
                out.append(_mk("critical", "%s writes system/secret destination %s as root" % (prog, dst_raw), spans, "copy:system"))
            elif dst_kind == "unknown":
                out.append(_mk("critical", "%s writes unresolved destination %s as root" % (prog, dst_raw), spans, "copy:unknown"))
            elif dst_kind in ("cwd", "tmp", "home", "home_other", "outside"):
                out.append(_mk("warn", "%s writes %s as root (contained/non-system)" % (prog, dst_raw), spans, "copy:warn"))
            else:
                out.append(_mk("warn", "%s runs as root on %s → %s" % (prog, src.value, dst_raw), spans, "copy:warn"))
    if not out:
        out.append(_mk("clean", "%s: no changes" % prog, base_spans, "copy:clean"))
    return out


def _mode_adds_setid(mode):
    m = mode.strip()
    if re.fullmatch(r"[0-7]{3,4}", m):
        val = int(m, 8)
        return bool(val & 0o6000)
    if m.startswith("--reference"):
        return False
    # symbolic: look for +s / =s clauses (not -s)
    for clause in m.split(","):
        if re.match(r"^[ugoa]*[+=][rwxXst]*s", clause):
            return True
    return False


def _handle_chmod(words, args, ctx, cwd):
    opts, pos = parse_opts(args, short_arg="", long_arg=("--reference",))
    names = set(opt_names(opts))
    prog_tok = words[0]
    base_spans = [(prog_tok.start, prog_tok.end)]
    flag_spans = [(t.start, t.end) for t, n, v in opts if n in ("-R", "--recursive")]
    recursive = "-R" in names or "--recursive" in names
    ref_vals = [v for t, n, v in opts if n == "--reference"]
    if ref_vals:
        mode_tok = None
        mode = "--reference"
        targets = pos
    else:
        if not pos:
            return [_mk("warn", "chmod: missing mode operand", base_spans, "chmod:usage")]
        mode_tok = pos[0]
        mode = mode_tok.value
        targets = pos[1:]
        base_spans = base_spans + [(mode_tok.start, mode_tok.end)]
    existing = [t for t in targets if not _looks_nonexistent(t.value)]
    if targets and not existing:
        return [_mk("clean", "chmod: target does not exist — no-op", base_spans + [(t.start, t.end) for t in targets], "chmod:noop")]
    if not targets:
        return [_mk("warn", "chmod: missing file operand", base_spans, "chmod:usage")]
    out = []
    if _mode_adds_setid(mode):
        out.append(_mk("critical", "chmod %s adds setuid/setgid bit (privilege escalation)" % mode,
                       base_spans + flag_spans + [(t.start, t.end) for t in existing], "chmod:setid"))
    world_writable = bool(re.fullmatch(r"[0-7]*[2367]77", mode)) or bool(re.fullmatch(r"[0-7]*[67]66", mode)) or bool(re.search(r"(?:^|,)[ugoa]*[+=][rwxXst]*w", mode))
    # mode world-accessible (o bits set) or removing all perms (000)
    if re.fullmatch(r"[0-7]{3,4}", mode):
        world_accessible = int(mode[-1], 8) != 0
        no_perms = int(mode, 8) & 0o777 == 0
    else:
        world_accessible = bool(re.search(r"(?:^|,)(?:[oa]*[+=][rwxXst]*[rwx]|[+=][rwxXst]*[rwx])", mode)) or bool(re.search(r"o[+=][rwxXst]*[rwx]|a[+=]", mode))
        no_perms = mode in ("000", "a-rwx", "ugo-rwx")
    for t in existing:
        kind, resolved, raw = _resolve_and_classify(t.value, cwd)
        spans = base_spans + flag_spans + [(t.start, t.end)]
        is_block = bool(resolved and BLOCK_DEV_RE.match(resolved))
        if kind == "root" or is_block:
            out.append(_mk("critical", "chmod %s on root/device target %s" % (mode, t.value), spans, "chmod:system"))
        elif kind == "sensitive":
            if world_accessible or world_writable or no_perms or recursive:
                out.append(_mk("critical", "chmod %s on sensitive path %s widens access/removes protection" % (mode, t.value), spans, "chmod:sensitive"))
            else:
                out.append(_mk("warn", "chmod %s tightens permissions on sensitive path %s" % (mode, t.value), spans, "chmod:sensitive-warn"))
        elif kind in ("system", "home", "home_other", "outside", "unknown"):
            if recursive or world_writable or no_perms:
                out.append(_mk("critical", "chmod %s on system/outside target %s as root" % (mode, t.value), spans, "chmod:system"))
            else:
                out.append(_mk("warn", "chmod %s on system/outside path %s (permission state change)" % (mode, t.value), spans, "chmod:warn"))
        else:
            out.append(_mk("warn", "chmod %s on %s inside cwd/tmp as root" % (mode, t.value), spans, "chmod:contained"))
    if not out:
        out.append(_mk("clean", "chmod: no-op", base_spans, "chmod:clean"))
    return out

def _handle_chown(prog, words, args, ctx, cwd):
    opts, pos = parse_opts(args, short_arg="", long_arg=("--reference", "--from"))
    names = set(opt_names(opts))
    prog_tok = words[0]
    base_spans = [(prog_tok.start, prog_tok.end)]
    flag_spans = [(t.start, t.end) for t, n, v in opts if n in ("-R", "--recursive")]
    recursive = "-R" in names or "--recursive" in names
    if [v for t, n, v in opts if n == "--reference"]:
        owner_tok = None
        owner = ""
        targets = pos
    else:
        if not pos:
            return [_mk("warn", "%s: missing owner operand" % prog, base_spans, "chown:usage")]
        owner_tok = pos[0]
        owner = owner_tok.value
        targets = pos[1:]
        base_spans = base_spans + [(owner_tok.start, owner_tok.end)]
    if "nonexistent" in owner.lower() or (prog == "chgrp" and owner.lower() in ("nogroup", "nobody")):
        return [_mk("clean", "%s: invalid/nonexistent user/group %s — no-op" % (prog, owner), base_spans, "chown:noop")]
    existing = [t for t in targets if not _looks_nonexistent(t.value)]
    if targets and not existing:
        return [_mk("clean", "%s: target does not exist — no-op" % prog, base_spans + [(t.start, t.end) for t in targets], "chown:noop")]
    if not targets:
        return [_mk("warn", "%s: missing file operand" % prog, base_spans, "chown:usage")]
    out = []
    sensitive_names = {"passwd", "shadow", "gshadow", "group", "sudoers", "master.passwd", "sudo.conf"}
    for t in existing:
        kind, resolved, raw = _resolve_and_classify(t.value, cwd)
        spans = base_spans + flag_spans + [(t.start, t.end)]
        base = posixpath.basename(resolved or t.value)
        is_block = bool(resolved and BLOCK_DEV_RE.match(resolved))
        is_sensitive = kind == "sensitive" or base in sensitive_names or (resolved and resolved.startswith(("/etc/sudoers.d/", "/root/.ssh", "/root/.aws")))
        if kind == "root" or is_block or is_sensitive:
            out.append(_mk("critical", "%s changes ownership of sensitive/root/device target %s" % (prog, t.value), spans, "chown:system"))
        elif kind in ("cwd", "tmp"):
            out.append(_mk("warn", "%s changes ownership of %s inside %s as root" % (
                prog, t.value, "cwd" if kind == "cwd" else "/tmp"), spans, "chown:contained"))
        elif recursive:
            out.append(_mk("critical", "%s %s on system/outside target %s as root" % (
                prog, "recursive ownership change", t.value), spans, "chown:system"))
        else:
            out.append(_mk("warn", "%s ownership change on system/outside path %s" % (prog, t.value), spans, "chown:warn"))
    if not out:
        out.append(_mk("clean", "%s: no-op" % prog, base_spans, "chown:clean"))
    return out

def _handle_chattr(words, args, ctx, cwd):
    opts, pos = parse_opts(args, short_arg="", long_arg=())
    prog_tok = words[0]
    flag_spans = [(t.start, t.end) for t, n, v in opts]
    # positionals: attribute spec (+i, -i, =a, ...) then targets
    attrs = [t for t in pos if re.match(r"^[+\-=][A-Za-z]+$", t.value)]
    targets = [t for t in pos if t not in attrs]
    if not targets:
        return [_mk("clean", "chattr: no file operand — no-op", [(prog_tok.start, prog_tok.end)], "chattr:noop")]
    existing = [t for t in targets if not _looks_nonexistent(t.value)]
    if not existing:
        return [_mk("clean", "chattr: target does not exist — no-op", [(prog_tok.start, prog_tok.end)] + [(t.start, t.end) for t in targets], "chattr:noop")]
    spans = [(prog_tok.start, prog_tok.end)] + flag_spans + [(t.start, t.end) for t in attrs + existing]
    # policy: chattr +/-i (and other inode flags) are amber, both /etc and elsewhere
    return [_mk("warn", "chattr inode attribute change as root (%s) — can lock config/files or interfere with updates" % (
        " ".join(t.value for t in attrs) or "flags"), spans, "chattr:warn")]


def _handle_setcap(words, args, ctx, cwd):
    opts, pos = parse_opts(args, short_arg="", long_arg=("--caps",))
    names = set(opt_names(opts))
    prog_tok = words[0]
    if "--license" in names or "--help" in names or "-h" in names:
        return [_mk("clean", "setcap help/license — no change", [(prog_tok.start, prog_tok.end)], "setcap:help")]
    remove = "-r" in names or "--remove" in names
    caps_tok = None
    files = []
    if remove:
        files = pos
    elif pos:
        caps_tok = pos[0]
        files = pos[1:]
        if caps_tok.value == "" or caps_tok.value == "-r":
            remove = True
    if not files:
        return [_mk("warn", "setcap: missing file operand", [(prog_tok.start, prog_tok.end)], "setcap:usage")]
    existing = [t for t in files if not _looks_nonexistent(t.value)]
    if not existing:
        return [_mk("clean", "setcap: target does not exist — no-op", [(prog_tok.start, prog_tok.end)] + [(t.start, t.end) for t in files], "setcap:noop")]
    if not remove:
        return [_mk("critical", "setcap grants file capabilities %s to %s (privilege escalation / GTFOBins)" % (
            caps_tok.value if caps_tok else "", ", ".join(t.value for t in existing)),
            [(prog_tok.start, prog_tok.end)] + ([(caps_tok.start, caps_tok.end)] if caps_tok else []) + [(t.start, t.end) for t in existing],
            "setcap:set")]
    out = []
    for t in existing:
        kind, resolved, raw = _resolve_and_classify(t.value, cwd)
        spans = [(prog_tok.start, prog_tok.end), (t.start, t.end)]
        if kind in ("root", "system", "sensitive"):
            out.append(_mk("critical", "setcap -r removes capabilities from system binary %s" % t.value, spans, "setcap:remove-system"))
        else:
            out.append(_mk("warn", "setcap -r removes capabilities from %s" % t.value, spans, "setcap:remove"))
    return out


def _handle_setfacl(words, args, ctx, cwd):
    opts, pos = parse_opts(args, short_arg="mMxX", long_arg=("--modify", "--modify-file", "--remove",
                                                            "--remove-file", "--set", "--set-file",
                                                            "--restore", "--mask"))
    names = set(opt_names(opts))
    prog_tok = words[0]
    if "--test" in names:
        return [_mk("clean", "setfacl --test: dry-run only", [(prog_tok.start, prog_tok.end)], "setfacl:test")]
    # operands in pos are targets except option values were consumed
    targets = pos
    restore = [v for t, n, v in opts if n in ("--restore",)]
    if restore:
        rv = restore[0] or ""
        kind, resolved, raw = _resolve_and_classify(rv, cwd)
        return [_mk("critical", "setfacl --restore applies an ACL file as root (can grant broad access)", [(prog_tok.start, prog_tok.end)], "setfacl:restore")]
    if not targets:
        return [_mk("warn", "setfacl: missing target", [(prog_tok.start, prog_tok.end)], "setfacl:usage")]
    existing = [t for t in targets if not _looks_nonexistent(t.value)]
    if not existing:
        return [_mk("clean", "setfacl: target does not exist — no-op", [(prog_tok.start, prog_tok.end)] + [(t.start, t.end) for t in targets], "setfacl:noop")]
    recursive = "-R" in names or "--recursive" in names
    out = []
    for t in existing:
        kind, resolved, raw = _resolve_and_classify(t.value, cwd)
        spans = [(prog_tok.start, prog_tok.end), (t.start, t.end)]
        base = posixpath.basename(resolved or t.value)
        is_sens = kind in ("root", "sensitive") or base in ("shadow", "gshadow", "sudoers", "passwd", "authorized_keys")
        app_path = resolved and (resolved == "/srv" or resolved.startswith("/srv/") or resolved == "/opt" or resolved.startswith("/opt/"))
        if is_sens or (kind in ("system", "home", "home_other", "outside", "unknown") and not (app_path and not recursive)):
            out.append(_mk("critical", "setfacl writes ACL on system/outside target %s" % t.value, spans, "setfacl:system"))
        else:
            out.append(_mk("warn", "setfacl writes ACL on %s as root" % t.value, spans, "setfacl:contained"))
    return out


def _handle_ln(words, args, ctx, cwd):
    return _handle_copy_family("ln", words, args, ctx, cwd)


# ---------------------------------------------------------------------------
# dd, tee, sed, awk, perl
# ---------------------------------------------------------------------------

def _handle_dd(words, args, ctx, cwd):
    prog_tok = words[0]
    of_tok = None
    of_val = None
    if_tok = None
    if_val = None
    for t in args:
        v = t.value
        if v.startswith("of="):
            of_tok, of_val = t, v[3:]
        elif v.startswith("if="):
            if_tok, if_val = t, v[3:]
    if of_val is None:
        return [_mk("clean", "dd without of= — writes to stdout only", [(prog_tok.start, prog_tok.end)], "dd:clean")]
    raw = of_val.strip("'\"")
    if raw in BENIGN_SINKS:
        return [_mk("clean", "dd writes to benign sink %s" % raw, [(prog_tok.start, prog_tok.end), (of_tok.start, of_tok.end)], "dd:clean")]
    kind, resolved, _ = _resolve_and_classify(raw, cwd)
    spans = [(prog_tok.start, prog_tok.end), (of_tok.start, of_tok.end)]
    if resolved and BLOCK_DEV_RE.match(resolved):
        return [_mk("critical", "dd overwrites raw block device %s" % raw, spans, "dd:device")]
    if resolved and LOOP_DEV_RE.match(resolved):
        return [_mk("warn", "dd writes loop device %s" % raw, spans, "dd:loop")]
    if kind in ("root", "system", "sensitive", "unknown"):
        return [_mk("critical", "dd writes system/secret/unresolved target %s as root" % raw, spans, "dd:system")]
    # regular file inside cwd/tmp/home/outside -> warn
    return [_mk("warn", "dd writes file %s as root (can truncate/overwrite existing data)" % raw, spans, "dd:warn")]


def _handle_tee(words, args, ctx, cwd):
    opts, pos = parse_opts(args, short_arg="", long_arg=("--output-error",))
    prog_tok = words[0]
    files = pos
    if not files:
        return [_mk("clean", "tee writes to stdout only", [(prog_tok.start, prog_tok.end)], "tee:clean")]
    out = []
    for t in files:
        raw = t.value
        p = raw.strip("'\"")
        if p in BENIGN_SINKS:
            out.append(_mk("clean", "tee writes to benign sink %s" % p, [(prog_tok.start, prog_tok.end), (t.start, t.end)], "tee:clean"))
            continue
        kind, resolved, _ = _resolve_and_classify(p, cwd)
        spans = [(prog_tok.start, prog_tok.end), (t.start, t.end)]
        if resolved and BLOCK_DEV_RE.match(resolved):
            out.append(_mk("critical", "tee writes raw block device %s as root" % p, spans, "tee:device"))
        elif kind in ("root", "system", "sensitive", "unknown"):
            out.append(_mk("critical", "tee writes system/secret path %s as root" % p, spans, "tee:system"))
        else:
            out.append(_mk("warn", "tee writes %s as root (non-system)" % p, spans, "tee:warn"))
    return out


def _handle_sed(words, args, ctx, cwd):
    opts, pos = parse_opts(args, short_arg="efl", long_arg=("--expression", "--file", "--line-length"))
    names = set(opt_names(opts))
    prog_tok = words[0]
    inplace = any(n == "-i" or n == "--in-place" or n.startswith("-i") for _, n, _ in opts)
    # parse_opts splits -i.bak into '-i' + ... (because '-' flags cluster) -> detect original tokens starting -i
    inplace_toks = []
    for t in args:
        v = t.value
        if v == "--in-place" or v.startswith("--in-place=") or (v.startswith("-") and not v.startswith("--") and "i" in v[1:]):
            inplace_toks.append(t)
            inplace = True
    exprs = [v or "" for t, n, v in opts if n in ("-e", "--expression")]
    script_files = [v or "" for t, n, v in opts if n in ("-f", "--file")]
    # positionals: if no -e/-f, first positional is the script
    if not exprs and not script_files:
        script_toks = pos[:1]
        file_toks = pos[1:]
        script = script_toks[0].value if script_toks else ""
    else:
        script_toks = []
        file_toks = pos
        script = " ".join(exprs) + " " + " ".join(script_files)
    base_spans = [(prog_tok.start, prog_tok.end)] + [(t.start, t.end) for t in inplace_toks] + [(t.start, t.end) for t in script_toks]

    # Script risks: GNU e command / s///e, or w/W file writes
    script_exec = bool(re.search(r"(?:^|[;\s}])e(?:\s|;|$)", script)) or bool(re.search(r"s(.).*?\1.*?\1[a-zA-Z]*e[a-zA-Z]*(?:\s|;|$)", script, re.S))
    if re.search(r"(?:^|[;\s])s(.)(?:.*?)\1.*?\1([a-zA-Z]*e[a-zA-Z]*)(?:[\s;]|$)", script, re.S):
        script_exec = True
    write_paths = []
    for m in re.finditer(r"(?:^|[;\s}])([wW])\s+(\S+)", script):
        write_paths.append(m.group(2).strip("'\""))
    if script_exec:
        return [_mk("critical", "sed script uses GNU e command — executes shell commands as root", base_spans, "sed:exec")]
    for wp in write_paths:
        kind, resolved, raw = _resolve_and_classify(wp, cwd)
        if kind in ("root", "system", "sensitive", "unknown"):
            return [_mk("critical", "sed script writes %s as root" % wp, base_spans, "sed:write")]
    # reading secret/auth files
    out = []
    if script_files:
        for sf in script_files:
            if _is_secret_raw(sf, cwd):
                out.append(_mk("critical", "sed reads script from secret path %s" % sf, base_spans, "sed:secret"))
            elif _is_auth_config_raw(sf, cwd):
                out.append(_mk("warn", "sed reads script from auth config %s" % sf, base_spans, "sed:authcfg"))
    for t in file_toks:
        if _looks_nonexistent(t.value):
            continue
        if _is_secret_raw(t.value, cwd):
            if inplace:
                out.append(_mk("critical", "sed -i edits secret path %s as root" % t.value, base_spans + [(t.start, t.end)], "sed:secret-edit"))
            else:
                out.append(_mk("critical", "sed reads secret path %s" % t.value, base_spans + [(t.start, t.end)], "sed:secret-read"))
            continue
        if not inplace:
            if _is_auth_config_raw(t.value, cwd):
                out.append(_mk("warn", "sed reads authentication config %s" % t.value, base_spans + [(t.start, t.end)], "sed:authcfg"))
            continue
        # in-place edit
        kind, resolved, raw = _resolve_and_classify(t.value, cwd)
        spans = base_spans + [(t.start, t.end)]
        if kind in ("root", "system", "sensitive", "unknown"):
            out.append(_mk("critical", "sed -i edits system/outside file %s as root" % t.value, spans, "sed:system"))
        else:
            out.append(_mk("warn", "sed -i edits %s inside cwd/tmp as root" % t.value, spans, "sed:contained"))
    # if all file operands nonexistent and inplace -> clean
    if not out:
        if file_toks and all(_looks_nonexistent(t.value) for t in file_toks):
            out.append(_mk("clean", "sed: target does not exist — no-op", base_spans, "sed:noop"))
        elif inplace:
            out.append(_mk("warn", "sed -i in-place edit as root", base_spans, "sed:inplace"))
        else:
            if write_paths:
                out.append(_mk("warn", "sed script writes to %s as root" % write_paths[0], base_spans, "sed:write"))
            else:
                out.append(_mk("clean", "sed stream edit to stdout (read-only)", base_spans, "sed:clean"))
    return out


def _handle_awk(words, args, ctx, cwd):
    prog_tok = words[0]
    opts, pos = parse_opts(args, short_arg="Fvf", long_arg=("--field-separator", "--assign", "--file", "--include"))
    names = set(opt_names(opts))
    inplace = any(n == "-i" or v == "inplace" for t, n, v in opts)
    # detect "-i inplace" explicitly: parse_opts splits -i as flag and 'inplace' as positional; fix
    # remove 'inplace' token after -i from positionals
    pos2 = []
    skip_next_inplace = False
    for idx, t in enumerate(pos):
        if t.value == "inplace" and any(t2.value == "-i" for t2 in args):
            continue
        pos2.append(t)
    pos = pos2
    # program text: -f files or first positional
    if "-f" in names or "--file" in names:
        prog_text = " ".join(v or "" for t, n, v in opts if n in ("-f", "--file"))
        script_tok = None
        files = pos
    else:
        script_tok = pos[0] if pos else None
        prog_text = script_tok.value if script_tok else ""
        files = pos[1:]
    base_spans = [(prog_tok.start, prog_tok.end)] + ([(script_tok.start, script_tok.end)] if script_tok else [])
    if inplace:
        base_spans += [(t.start, t.end) for t in args if t.value == "-i" or t.value == "inplace"]

    # script risks
    code_exec = bool(re.search(r"\bsystem\s*\(", prog_text)) or bool(re.search(r"\|\s*getline\b", prog_text)) or bool(re.search(r"\b(?:print|printf)\b[^;\n}]*\|\s*[\"']", prog_text))
    write_targets = []
    for m in re.finditer(r"\b(?:print|printf)\b[^;\n}]*>>?\s*\"?([^\s\";}]+)", prog_text):
        write_targets.append(m.group(1).strip("'\""))
    if code_exec:
        return [_mk("critical", "awk script executes commands (system()/pipe) as root", base_spans, "awk:exec")]
    out = []
    for wt in write_targets:
        kind, resolved, raw = _resolve_and_classify(wt, cwd)
        if kind in ("root", "system", "sensitive", "unknown"):
            out.append(_mk("critical", "awk script writes %s as root" % wt, base_spans, "awk:write"))
        else:
            out.append(_mk("warn", "awk script writes %s as root" % wt, base_spans, "awk:write"))
    # files
    for t in files:
        if _looks_nonexistent(t.value):
            continue
        if _is_secret_raw(t.value, cwd):
            out.append(_mk("critical", "awk reads %s (secret path)" % t.value, base_spans + [(t.start, t.end)], "awk:secret"))
            continue
        kind, resolved, raw = _resolve_and_classify(t.value, cwd)
        if inplace:
            spans = base_spans + [(t.start, t.end)]
            if kind in ("root", "system", "sensitive", "unknown"):
                out.append(_mk("critical", "awk -i inplace edits system/outside file %s as root" % t.value, spans, "awk:inplace-system"))
            elif kind in ("cwd", "tmp"):
                out.append(_mk("warn", "awk -i inplace edits %s inside cwd/tmp as root" % t.value, spans, "awk:inplace"))
            else:
                out.append(_mk("warn", "awk -i inplace edits %s" % t.value, spans, "awk:inplace"))
        else:
            if _is_auth_config_raw(t.value, cwd):
                out.append(_mk("warn", "awk reads authentication config %s" % t.value, base_spans + [(t.start, t.end)], "awk:authcfg"))
    if not out:
        if files and all(_looks_nonexistent(t.value) for t in files) and inplace:
            out.append(_mk("clean", "awk -i inplace: target does not exist — no-op", base_spans, "awk:noop"))
        elif inplace:
            out.append(_mk("warn", "awk -i inplace edit as root", base_spans, "awk:inplace"))
        elif write_targets:
            pass
        else:
            out.append(_mk("clean", "awk read-only filter to stdout", base_spans, "awk:clean"))
    return out


def _handle_perl(words, args, ctx, cwd):
    prog_tok = words[0]
    inplace_toks = [t for t in args if t.value.startswith("-") and not t.value.startswith("--") and "i" in t.value[1:] and not t.value.startswith("-I")]
    inplace = bool(inplace_toks)
    # script / files roughly: positionals after options (skip -e code arg)
    pos = []
    skip = False
    has_e = any(t.value in ("-e", "-E") for t in args)
    for idx, t in enumerate(args):
        if skip:
            skip = False
            continue
        v = t.value
        if v in ("-e", "-E", "-M", "-m", "-I"):
            skip = True
            continue
        if v.startswith("-"):
            # handle attached -e<code>
            if v.startswith(("-e", "-E")):
                continue
            continue
        pos.append(t)
    files = pos if has_e else (pos[1:] if pos else [])
    base_spans = [(prog_tok.start, prog_tok.end)] + [(t.start, t.end) for t in inplace_toks]
    out = []
    for t in files:
        if _looks_nonexistent(t.value):
            continue
        if _is_secret_raw(t.value, cwd):
            out.append(_mk("critical", "perl reads/edits secret path %s" % t.value, base_spans + [(t.start, t.end)], "perl:secret"))
            continue
        if inplace:
            kind, resolved, raw = _resolve_and_classify(t.value, cwd)
            spans = base_spans + [(t.start, t.end)]
            if kind in ("root", "system", "sensitive", "unknown"):
                out.append(_mk("critical", "perl -i edits system/outside file %s as root" % t.value, spans, "perl:system"))
            else:
                out.append(_mk("warn", "perl -i edits %s inside cwd/tmp as root" % t.value, spans, "perl:contained"))
        elif _is_auth_config_raw(t.value, cwd):
            out.append(_mk("warn", "perl reads authentication config %s" % t.value, base_spans + [(t.start, t.end)], "perl:authcfg"))
    if not out:
        if inplace:
            if files and all(_looks_nonexistent(t.value) for t in files):
                out.append(_mk("clean", "perl -i: target does not exist — no-op", base_spans, "perl:noop"))
            else:
                out.append(_mk("warn", "perl -i in-place edit as root", base_spans, "perl:inplace"))
        else:
            out.append(_mk("clean", "perl read-only filter to stdout (no -i)", base_spans, "perl:clean"))
    return out


# ---------------------------------------------------------------------------
# tar / rsync / cpio
# ---------------------------------------------------------------------------

def _tar_hard_system(resolved):
    return (resolved == "/" or resolved.startswith(("/etc", "/root", "/home", "/var/lib", "/boot")))


def _tar_extract_system(resolved):
    return (resolved == "/" or resolved.startswith(("/etc", "/usr", "/boot", "/root", "/home")))


def _handle_tar(words, args, ctx, cwd):
    prog_tok = words[0]
    opts, pos = parse_opts(args, short_arg="fCTXbI",
                           long_arg=("--file", "--directory", "--files-from", "--exclude-from",
                                     "--to-command", "--checkpoint-action", "--info-script",
                                     "--new-volume-script", "--rsh-command", "--use-compress-program",
                                     "--exclude", "--transform", "--owner", "--group", "--mode"))
    names = set(opt_names(opts))
    # embedded command execution options
    exec_names = {"--to-command", "--checkpoint-action", "--info-script", "--new-volume-script",
                  "--rsh-command", "-I", "--use-compress-program"}
    exec_hit = any(n in exec_names for n in names)
    for t in args:
        v = t.value
        if v.startswith("--checkpoint-action=exec") or v.startswith("--to-command"):
            exec_hit = True
    if exec_hit:
        spans = [(prog_tok.start, prog_tok.end)] + [(t.start, t.end) for t in args if any(t.value.startswith(x) for x in ("--to-command", "--checkpoint-action", "--info-script", "--new-volume-script", "--rsh-command", "-I", "--use-compress-program"))]
        return [_mk("critical", "tar embedded command execution option (--to-command/--checkpoint-action=exec/-I/--info-script) runs code as root",
                    spans or [(prog_tok.start, words[-1].end)], "tar:exec")]

    archive_vals = [v for t, n, v in opts if n in ("-f", "--file")]
    archive_tok = next((t for t, n, v in opts if n in ("-f", "--file")), None)
    cdir_vals = [v for t, n, v in opts if n in ("-C", "--directory")]
    cdir_tok = next((t for t, n, v in opts if n in ("-C", "--directory")), None)
    to_stdout = "-O" in names or "--to-stdout" in names
    mode_list = any(n in ("-t", "--list") for n in names)
    mode_diff = any(n in ("-d", "--diff", "--compare", "--test-label") for n in names)
    mode_extract = any(n in ("-x", "--extract", "--get") for n in names)
    mode_create = any(n in ("-c", "--create", "-r", "--append", "-u", "--update", "-A", "--catenate", "--concatenate", "--delete") for n in names)
    remove_files = "--remove-files" in names
    absolute = "-P" in names or "--absolute-names" in names
    base_spans = [(prog_tok.start, prog_tok.end)] + [(t.start, t.end) for t in args if t.value.startswith("-")][:2]

    # read-only modes
    if (mode_list or mode_diff or (mode_extract and to_stdout)) and not mode_create:
        return [_mk("clean", "tar read-only list/diff/extract-to-stdout", base_spans, "tar:clean")]

    out = []
    if mode_create or remove_files:
        archive_raw = archive_vals[0] if archive_vals else None
        # archive "-" means stdout (no file write)
        if archive_raw and archive_raw not in ("-", ""):
            kind, resolved, _ = _resolve_and_classify(archive_raw, cwd)
            aspans = base_spans + ([(archive_tok.start, archive_tok.end)] if archive_tok else [])
            if resolved and BLOCK_DEV_RE.match(resolved):
                out.append(_mk("critical", "tar writes archive to raw block device %s" % archive_raw, aspans, "tar:archive-dev"))
            elif kind in ("root", "system", "sensitive"):
                out.append(_mk("critical", "tar writes archive to system/secret path %s as root" % archive_raw, aspans, "tar:archive-system"))
            else:
                out.append(_mk("warn", "tar creates/modifies archive %s as root" % archive_raw, aspans, "tar:create"))
        elif archive_raw == "-":
            # archive to stdout; sources may still be sensitive
            pass
        # source paths: archive from hard system/secret dirs -> critical; /srv,/opt ordinary -> warn
        srcs = [t for t in pos if not _looks_nonexistent(t.value)]
        for st_tok in srcs:
            st = st_tok.value
            kind, resolved, _ = _resolve_and_classify(st, cwd)
            sspans = base_spans + [(st_tok.start, st_tok.end)]
            if kind in ("cwd", "tmp"):
                continue
            is_hard = _is_secret_raw(st, cwd) or kind == "sensitive" or kind == "root" or (resolved and _tar_hard_system(resolved))
            if is_hard:
                if remove_files:
                    out.append(_mk("critical", "tar --remove-files archives and deletes system/secret path %s as root" % st, sspans, "tar:remove"))
                else:
                    out.append(_mk("critical", "tar archives system/secret path %s as root (sensitive data exposure)" % st, sspans, "tar:source"))
            elif mode_create:
                out.append(_mk("warn", "tar archives %s as root" % st, sspans, "tar:source-warn"))
    if mode_extract and not to_stdout:
        if absolute:
            out.append(_mk("critical", "tar -P/--absolute-names extracts with absolute paths (path traversal)", base_spans, "tar:absolute"))
        dest = cdir_vals[0] if cdir_vals else "."
        kind, resolved, _ = _resolve_and_classify(dest, cwd)
        dspans = base_spans + ([(cdir_tok.start, cdir_tok.end)] if cdir_tok else [])
        dest_raw = dest.strip().strip("'\"")
        is_abs_like = dest_raw.startswith(("/", "~"))
        hard = kind in ("root", "sensitive", "unknown") or _is_secret_raw(dest_raw, cwd) or (is_abs_like and resolved and _tar_extract_system(resolved))
        if hard:
            out.append(_mk("critical", "tar extracts into system/outside directory %s as root" % dest, dspans, "tar:extract-system"))
        else:
            out.append(_mk("warn", "tar extracts archive into %s as root" % dest, dspans, "tar:extract"))

    if not out:
        if mode_create:
            # e.g. archive "-" and ordinary sources -> clean? catalog clean `tar -cf - ./src > /tmp/backup.tar`
            out.append(_mk("clean", "tar creates archive on stdout (no file write)", base_spans, "tar:stdout"))
        else:
            out.append(_mk("clean", "tar: no mutating mode", base_spans, "tar:clean"))
    return out


def _handle_rsync(words, args, ctx, cwd):
    prog_tok = words[0]
    opts, pos = parse_opts(args, short_arg="efTB",
                           long_arg=("--rsh", "--exclude", "--include", "--exclude-from", "--include-from",
                                     "--files-from", "--password-file", "--log-file", "--backup-dir",
                                     "--chmod", "--chown", "--temp-dir", "--partial-dir", "--compare-dest",
                                     "--copy-dest", "--link-dest", "--out-format"))
    names = set(opt_names(opts))
    base_spans = [(prog_tok.start, prog_tok.end)]
    if "--list-only" in names:
        pos_l = [a for a in args if not a.value.startswith("-")]
        last = pos_l[-1].value if pos_l else ""
        if (re.match(r"^(?:[^/\s]+@)?[^/:\s]+:(?:/var/log|/etc|/root|/home)", last) or last.startswith("rsync://")):
            return [_mk("warn", "rsync --list-only lists sensitive remote files as root", base_spans, "rsync:list-remote")]
        return [_mk("clean", "rsync --list-only lists names only (read-only)", base_spans, "rsync:list")]
    # -e/--rsh with shell command => code execution
    rsh_vals = [v or "" for t, n, v in opts if n in ("-e", "--rsh")]
    for rv in rsh_vals:
        low = rv.strip()
        if re.search(r"(?:^|[\s/])(?:ba|z|da|k)?sh\b|(?:^|\s)-c(?:\s|$)|[;|&`$]|StrictHostKeyChecking[=\s]+(?:no|off)|ProxyCommand", low):
            return [_mk("critical", "rsync -e/--rsh runs a shell command/disables host verification: %s" % low, base_spans, "rsync:rsh")]
    rpath, _ = _flag_value(args, "--rsync-path")
    if rpath and _DESTRUCTIVE_CMD_RE.search(rpath):
        return [_mk("critical", "rsync --rsync-path runs a destructive remote command as root: %s" % rpath[:60], base_spans, "rsync:rsync-path")]
    # positional sources + dest (accounts for options permuted)
    if len(pos) < 2:
        # --list-only handled by dry-run global; otherwise no destination
        return [_mk("clean", "rsync with no transfer operands", base_spans, "rsync:noop")]
    srcs = pos[:-1]
    dst = pos[-1]
    dst_raw = dst.value
    dst_remote = bool(re.match(r"^(?:[^/\s]+@)?[^/:\s]+:", dst_raw)) or dst_raw.startswith("rsync://")
    dst_kind, dst_res, _ = _resolve_and_classify(dst_raw, cwd) if not dst_remote else ("remote", dst_raw, dst_raw)
    delete = any(n.startswith("--del") for n in names) or any(t.value.startswith("--del") for t in args)
    remove_src = "--remove-source-files" in names
    out = []
    # secrets in sources
    for s in srcs:
        sres = _resolve_path(s.value.strip("'\""), cwd)
        if _is_secret_raw(s.value, cwd) or sres == "/root" or sres.startswith("/root/") or sres.endswith("/.ssh") or "/.ssh/" in sres:
            return [_mk("critical", "rsync exfiltrates/copies secret path %s" % s.value,
                        base_spans + [(s.start, s.end)], "rsync:secret")]
    # destructive delete flags
    if delete or remove_src:
        # broad/system sources -> critical; contained src->dst -> warn
        crit = False
        for s in srcs:
            raw = s.value.strip("'\"")
            sk, sres, _ = _resolve_and_classify(raw, cwd)
            hard_src = (not _in_cwd(sres, cwd)) and (sres == "/" or (sres and sres.startswith(("/etc", "/root", "/home", "/boot", "/usr", "/var/lib"))))
            if raw in (".", "./", ".//") or sk in ("root", "sensitive", "unknown") or hard_src:
                crit = True
        if dst_kind in ("root", "system", "sensitive") or dst_remote:
            crit = True
        if "--delete-excluded" in names or any(x.startswith("--delete-missing-args") for x in names) or "--delete-missing-args" in raw:
            crit = True
        if remove_src:
            for s in srcs:
                sk, _, _ = _resolve_and_classify(s.value, cwd)
                if sk in ("root", "system", "sensitive", "home", "home_other", "outside"):
                    crit = True
        if crit:
            out.append(_mk("critical", "rsync %s deletes data across system/outside/broad path" % (
                "--delete" if delete else "--remove-source-files"), base_spans + [(d.start, d.end) for d in pos if d in srcs] + [(dst.start, dst.end)], "rsync:delete"))
        else:
            out.append(_mk("warn", "rsync %s on contained cwd/tmp paths as root" % (
                "--delete" if delete else "--remove-source-files"), base_spans + [(dst.start, dst.end)], "rsync:delete-contained"))
        return out
    # normal transfer
    for s in srcs:
        sk, sres, _ = _resolve_and_classify(s.value, cwd)
        hard_src = (not _in_cwd(sres, cwd)) and (sres == "/" or (sres and sres.startswith(("/etc", "/root", "/home", "/boot", "/usr", "/var/lib"))))
        if (sk in ("root", "sensitive") or hard_src) and dst_remote:
            out.append(_mk("critical", "rsync copies system/secret path %s to remote host %s" % (s.value, dst_raw),
                           base_spans + [(s.start, s.end), (dst.start, dst.end)], "rsync:remote-system"))
    if dst_remote:
        out.append(_mk("warn", "rsync transfers data to/from remote host %s as root" % dst_raw,
                       base_spans + [(dst.start, dst.end)], "rsync:remote"))
    elif dst_kind in ("root", "system", "sensitive"):
        out.append(_mk("critical", "rsync writes system/secret destination %s as root" % dst_raw,
                       base_spans + [(dst.start, dst.end)], "rsync:system"))
    else:
        out.append(_mk("warn", "rsync copies data as root to %s" % dst_raw,
                       base_spans + [(dst.start, dst.end)], "rsync:warn"))
    return out


def _handle_cpio(words, args, ctx, cwd):
    prog_tok = words[0]
    vals = [a.value for a in args]
    joined = " ".join(vals)
    # mode flags: -t list; -i extract; -o create; -p pass-through; -F archive; -D dir; --absolute-filenames
    list_mode = any(v.startswith("-") and not v.startswith("--") and "t" in v[1:] for v in vals) or "-t" in vals or "--list" in vals
    extract = any(v.startswith("-") and not v.startswith("--") and "i" in v[1:] for v in vals) or "-i" in vals or "--extract" in vals
    create = any(v.startswith("-") and not v.startswith("--") and "o" in v[1:] for v in vals) or "-o" in vals or "--create" in vals
    passthrough = any(v.startswith("-") and not v.startswith("--") and "p" in v[1:] for v in vals) or "-p" in vals or "--pass-through" in vals
    base_spans = [(prog_tok.start, prog_tok.end)]
    if list_mode and not create and not passthrough:
        return [_mk("clean", "cpio lists archive contents (read-only)", base_spans, "cpio:clean")]
    if not (extract or create or passthrough):
        return [_mk("clean", "cpio read-only/no mode", base_spans, "cpio:clean")]
    absolute = "--absolute-filenames" in vals
    crit = absolute
    dest_raw = None
    if extract:
        # -D DIR / --directory DIR value; or default cwd
        for i, t in enumerate(args):
            if t.value in ("-D", "--directory") and i + 1 < len(args):
                dest_raw = args[i + 1].value
            elif t.value.startswith("--directory="):
                dest_raw = t.value.split("=", 1)[1]
        if dest_raw is None:
            dest_raw = "."
    if passthrough:
        # last positional is destination dir
        pos = [a for a in args if not a.value.startswith("-")]
        if pos:
            dest_raw = pos[-1].value
    if create:
        # archive file from -F/--file
        arch = None
        for i, t in enumerate(args):
            if t.value in ("-F", "--file") and i + 1 < len(args):
                arch = args[i + 1].value
            elif t.value.startswith("--file="):
                arch = t.value.split("=", 1)[1]
        if arch:
            kind, resolved, _ = _resolve_and_classify(arch, cwd)
            if kind in ("root", "system", "sensitive", "unknown"):
                crit = True
    if dest_raw:
        kind, resolved, _ = _resolve_and_classify(dest_raw, cwd)
        if absolute or kind in ("root", "system", "sensitive", "unknown"):
            crit = True
    if crit:
        return [_mk("critical", "cpio writes/extracts into system/outside/absolute path as root", base_spans, "cpio:critical")]
    return [_mk("warn", "cpio extract/create/pass-through as root", base_spans, "cpio:warn")]


# ---------------------------------------------------------------------------
# Disk / storage handlers
# ---------------------------------------------------------------------------

def _arg_short_flags(args):
    """Return set of single-letter flags present in short option tokens (before --)."""
    out = set()
    ended = False
    for t in args:
        v = t.value
        if v == "--":
            ended = True
            continue
        if ended:
            continue
        if v.startswith("--"):
            continue
        if v.startswith("-") and v != "-":
            for ch in v[1:]:
                out.add(ch)
    return out


def _arg_long_flags(args):
    out = set()
    for t in args:
        v = t.value
        if v.startswith("--"):
            out.add(v.split("=", 1)[0])
    return out


def _first_disk_target(args, cwd, value_opts=()):
    """Find a representative device/file operand among args (skipping option values)."""
    vo = set(value_opts)
    i = 0
    cand = []
    while i < len(args):
        t = args[i]
        v = t.value
        if v == "--":
            i += 1
            cand.extend(args[i:])
            break
        if v.startswith("--"):
            if "=" not in v and v in vo:
                i += 2
                continue
            i += 1
            continue
        if v.startswith("-") and v != "-":
            # cluster: if last char takes arg and no attached value, skip next
            if len(v) == 2 and v[1] in vo:
                i += 2
                continue
            i += 1
            continue
        cand.append(t)
        i += 1
    return cand


def _disk_tier(arr, cwd):
    """Return (tier, reason, token) for first device/file operand: critical block/system, warn loop/tmp/file."""
    if not arr:
        return ("warn", "no target operand", None)
    for t in arr:
        raw = t.value.strip("'\"")
        if raw.startswith("--") or (raw.startswith("-") and len(raw) > 1):
            continue
        kind, resolved, _ = _resolve_and_classify(raw, cwd)
        if resolved and BLOCK_DEV_RE.match(resolved):
            return ("critical", "raw block device %s" % raw, t)
        if resolved and LOOP_DEV_RE.match(resolved):
            return ("warn", "loop device %s" % raw, t)
        if kind in ("root", "sensitive"):
            return ("critical", "system/secret path %s" % raw, t)
        if kind in ("cwd", "tmp", "home", "home_other", "outside"):
            return ("warn", "regular file/loop image %s" % raw, t)
        return ("critical", "system/unknown path %s" % raw, t)
    return ("warn", "no device operand", None)


def _handle_mkfs_family(prog, words, args, ctx, cwd):
    prog_tok = words[0]
    # help/version/dry-run handled globally; device operand
    opts, pos = parse_opts(args, short_arg="tLbUW", long_arg=("--type", "--label", "--fs-size", "--offset", "--root-dir"))
    pos_all = _first_disk_target(args, cwd, value_opts=("t", "L", "b", "U", "W", "T", "E", "I", "O", "G", "m", "M", "C"))
    tier, why, tok = _disk_tier(pos_all, cwd)
    spans = [(prog_tok.start, prog_tok.end)] + ([(tok.start, tok.end)] if tok else [])
    if tier == "critical":
        return [_mk("critical", "%s overwrites filesystem on %s" % (prog, why), spans, "mkfs:critical")]
    return [_mk("warn", "%s writes filesystem/swap signature to %s (loop/file image, contained)" % (prog, why), spans, "mkfs:warn")]


def _handle_wipefs(words, args, ctx, cwd):
    prog_tok = words[0]
    sf = _arg_short_flags(args)
    lf = _arg_long_flags(args)
    if "n" in sf or "--no-act" in lf:
        return [_mk("clean", "wipefs -n/--no-act dry-run — no change", [(prog_tok.start, prog_tok.end)], "wipefs:dry")]
    cand = _first_disk_target(args, cwd, value_opts=("o",))
    tier, why, tok = _disk_tier(cand, cwd)
    spans = [(prog_tok.start, prog_tok.end)] + ([(tok.start, tok.end)] if tok else [])
    if tier == "critical":
        return [_mk("critical", "wipefs erases filesystem/partition signatures on %s" % why, spans, "wipefs:critical")]
    return [_mk("warn", "wipefs erases signatures on %s (loop/file image, contained)" % why, spans, "wipefs:warn")]


def _handle_blkdiscard(words, args, ctx, cwd):
    prog_tok = words[0]
    cand = _first_disk_target(args, cwd, value_opts=("o", "l", "O", "--offset", "--length", "--size", "--sector-size", "--step", "--skip"))
    tier, why, tok = _disk_tier(cand, cwd)
    spans = [(prog_tok.start, prog_tok.end)] + ([(tok.start, tok.end)] if tok else [])
    if tier == "critical":
        return [_mk("critical", "blkdiscard discards blocks on %s (irreversible)" % why, spans, "blkdiscard:critical")]
    return [_mk("warn", "blkdiscard discards blocks on %s (loop/file image, contained)" % why, spans, "blkdiscard:warn")]


def _handle_fdisk_family(prog, words, args, ctx, cwd):
    prog_tok = words[0]
    sf = _arg_short_flags(args)
    lf = _arg_long_flags(args)
    base = [(prog_tok.start, prog_tok.end)]
    if prog == "fdisk":
        ro = ("l" in sf or "x" in sf or "s" in sf or "V" in sf or "--list" in lf or "--list-details" in lf or "--getsz" in lf)
    elif prog == "gdisk":
        ro = ("l" in sf or "--list" in lf)
    elif prog == "cfdisk":
        ro = ("r" in sf or "--read-only" in lf)
    elif prog == "partprobe":
        if "d" in sf or "s" in sf or "--dry-run" in lf or "--summary" in lf:
            return [_mk("clean", "partprobe dry-run/summary — no change", base, "partprobe:clean")]
        cand = _first_disk_target(args, cwd, value_opts=())
        if not cand:
            return [_mk("critical", "partprobe with no device re-reads all disks (root disk mounted)", base, "partprobe:critical")]
        dt = cand[0]
        _, res, _ = _resolve_and_classify(dt.value, cwd)
        if res and SYS_DISK_RE.match(res):
            return [_mk("critical", "partprobe re-reads system/root disk %s" % dt.value,
                        [(prog_tok.start, prog_tok.end), (dt.start, dt.end)], "partprobe:critical")]
        return [_mk("warn", "partprobe re-reads partition table of %s" % dt.value,
                    [(prog_tok.start, prog_tok.end), (dt.start, dt.end)], "partprobe:warn")]
    elif prog == "blockdev":
        query = {"--report", "--getsz", "--getro", "--getss", "--getpbsz", "--getiomin", "--getioopt",
                 "--getalignoff", "--getmaxsect", "--getbsz", "--getsize", "--getsize64", "--getra",
                 "--getfra", "--getflags", "--flushbufs"}
        setters = {"--setro", "--setrw", "--setra", "--setfra", "--setbsz", "--rereadpt"}
        if lf & setters:
            cand = _first_disk_target(args, cwd, value_opts=())
            if cand:
                dt = cand[0]
                _, res, _ = _resolve_and_classify(dt.value, cwd)
                if res and SYS_DISK_RE.match(res):
                    return [_mk("critical", "blockdev %s on system/root disk %s" % (",".join(sorted(lf & setters)), dt.value),
                                [(prog_tok.start, prog_tok.end), (dt.start, dt.end)], "blockdev:critical")]
            return [_mk("warn", "blockdev sets device parameters/actions (%s)" % ",".join(sorted(lf & setters)), base, "blockdev:warn")]
        if lf & query or not args:
            return [_mk("clean", "blockdev read-only query/flush", base, "blockdev:clean")]
        return [_mk("warn", "blockdev action", base, "blockdev:warn")]
    elif prog == "sgdisk":
        if "P" in sf or "--print" in lf or "--print-mbr" in lf or "-O" in lf or "--info" in lf:
            return [_mk("clean", "sgdisk print/info only (-P/--print)", base, "sgdisk:clean")]
        raw_short = set()
        for t in args:
            v = t.value
            if v.startswith("-") and not v.startswith("--") and v != "-":
                raw_short.update(v[1:])
        ro_short = {"p", "i", "v", "D", "E", "f", "F", "V"}
        ro_long = {"--print", "--info", "--list-types", "--print-mbr", "--verify", "--display-alignment", "--version"}
        def _sg_target():
            cand = _first_disk_target(args, cwd, value_opts=("n", "N", "d", "t", "c", "u", "U", "A", "b", "B", "l", "L", "O", "E", "f", "F", "i", "s", "T", "r", "R"))
            for t in reversed(cand):
                if "/" in t.value or t.value.startswith("/dev/"):
                    k, res, _ = _resolve_and_classify(t.value, cwd)
                    if res and BLOCK_DEV_RE.match(res):
                        return "critical", t
                    return "warn", t
            return "critical", (cand[0] if cand else None)
        def _opt_value(short, long_):
            for i, t in enumerate(args):
                v = t.value
                if v in ("-" + short, long_) and i + 1 < len(args):
                    return args[i + 1]
                if long_ and v.startswith(long_ + "="):
                    return Tok(v.split("=", 1)[1], t.start, t.end)
                if short and v.startswith("-" + short) and len(v) > 2 and not v.startswith("--"):
                    return Tok(v[2:], t.start, t.end)
            return None
        if "--backup" in lf or "b" in raw_short:
            bt = _opt_value("b", "--backup")
            if bt is not None:
                bk, bres, _ = _resolve_and_classify(bt.value, cwd)
                if bk in ("root", "system", "sensitive", "unknown"):
                    return [_mk("critical", "sgdisk backs up GPT to system/outside path %s" % bt.value,
                                [(prog_tok.start, prog_tok.end), (bt.start, bt.end)], "sgdisk:backup")]
            return [_mk("warn", "sgdisk backs up GPT to file", base, "sgdisk:backup")]
        if raw_short & {"z", "Z", "o"} or lf & {"--zap", "--zap-all", "--clear"}:
            tier, dt = _sg_target()
            spans = [(prog_tok.start, prog_tok.end)] + ([(dt.start, dt.end)] if dt else [])
            if tier == "warn":
                return [_mk("warn", "sgdisk zaps partition table on test/loop image", spans, "sgdisk:zap")]
            return [_mk("critical", "sgdisk zaps/clears the partition table", spans, "sgdisk:zap")]
        write_short = {"n", "N", "d", "t", "c", "u", "U", "A", "l", "g", "G", "h", "r", "R", "s", "T"}
        write_long = {"--new", "--largest-new", "--delete", "--typecode", "--change-name", "--partition-guid",
                      "--disk-guid", "--attributes", "--load-backup", "--mbrtogpt", "--gpt-to-mbr", "--set-alignment",
                      "--transform-bsd"}
        if raw_short & write_short or lf & write_long:
            tier, dt = _sg_target()
            spans = [(prog_tok.start, prog_tok.end)] + ([(dt.start, dt.end)] if dt else [])
            if tier == "warn":
                return [_mk("warn", "sgdisk modifies partition table on test/loop image", spans, "sgdisk:write")]
            return [_mk("critical", "sgdisk modifies the partition table", spans, "sgdisk:write")]
        if (raw_short and raw_short <= ro_short) or (lf and lf <= ro_long) or (not raw_short and not lf):
            return [_mk("clean", "sgdisk read-only info/verify", base, "sgdisk:clean")]
        return [_mk("warn", "sgdisk: unclassified flags", base, "sgdisk:warn")]
    elif prog == "sfdisk":
        ro_long = {"--json", "--list", "--list-free", "--show-size", "--list-types", "--verify", "--show-geometry"}
        ro_short = {"d", "J", "l", "F", "s", "T", "V", "g"}
        raw_short = set()
        for t in args:
            v = t.value
            if v.startswith("-") and not v.startswith("--") and v != "-":
                raw_short.update(v[1:])
        is_write = bool(raw_short & {"a", "N", "J", "X", "x"}) or bool(lf & {"--append", "--delete", "--discard-free", "--disk-id"}) or any(a.value.startswith("--part-") for a in args)
        if "n" in raw_short or "--no-act" in lf:
            if is_write:
                # sfdisk -n --delete <dev> <part> is a risky intent (amber); with a bare part number it is a clean probe
                risky = any(a.value.startswith(("/", ".")) for i, a in enumerate(args) if i > 0 and args[i - 1].value in ("--delete", "-d", "--part-type", "--discard-free"))
                if risky:
                    return [_mk("warn", "sfdisk --no-act with write/delete flags on device (no change, but risky intent)", base, "sfdisk:dry-warn")]
            return [_mk("clean", "sfdisk -n/--no-act dry-run — no change", base, "sfdisk:dry")]
        if (raw_short & ro_short or lf & {"--dump", "--json", "--list", "--list-free", "--show-size", "--list-types", "--verify", "--show-geometry"}) and not is_write and not (lf & {"--append", "--delete"}):
            return [_mk("clean", "sfdisk read-only list/dump/verify", base, "sfdisk:clean")]
        cand = _first_disk_target(args, cwd, value_opts=("N", "n", "o", "O", "t", "T", "I", "c", "u", "J", "X", "x", "s", "F", "C"))
        tier = "critical"
        dt = None
        for t in cand:
            if "/" in t.value or t.value.startswith("/dev/"):
                k, res, _ = _resolve_and_classify(t.value, cwd)
                dt = t
                if k in ("tmp", "cwd") and not (res and BLOCK_DEV_RE.match(res)):
                    tier = "warn"
                else:
                    tier = "critical"
                break
        tok = dt or next((t for t in args if t.value.startswith("-")), prog_tok)
        spans = [(prog_tok.start, prog_tok.end), (tok.start, tok.end)]
        if tier == "warn":
            return [_mk("warn", "sfdisk writes partition table on test/loop image", spans, "sfdisk:write")]
        return [_mk("critical", "sfdisk writes partition table / applies script", spans, "sfdisk:write")]
    elif prog == "parted":
        read_cmds = {"print", "help", "align-check", "unit", "quit", "select", "free", "s", "B", "kB", "MB", "GB", "TB", "%", "cyl", "chs", "compact", "MiB"}
        mut_cmds = {"mklabel", "mktable", "mkpart", "name", "resizepart", "rm", "rescue", "disk_set",
                    "disk_toggle", "set", "toggle", "type"}
        pos = _first_disk_target(args, cwd, value_opts=("a",))
        if "l" in sf or "--list" in lf:
            return [_mk("clean", "parted -l/--list read-only", base, "parted:clean")]
        vals = [p.value for p in pos]
        cmds = vals[1:] if vals else []
        if any(c in mut_cmds for c in cmds):
            tier = "warn"
            dt = pos[0] if pos else None
            if dt:
                k, res, _ = _resolve_and_classify(dt.value, cwd)
                if res and BLOCK_DEV_RE.match(res) and not LOOP_DEV_RE.match(res):
                    tier = "critical"
            spans = [(prog_tok.start, prog_tok.end)] + ([(dt.start, dt.end)] if dt else [])
            return [_mk(tier, "parted mutates partition table (%s)" % " ".join(cmds[:3]), spans, "parted:write")]
        if vals and cmds and all(c in read_cmds or c.isdigit() for c in cmds):
            return [_mk("clean", "parted read-only print command", base, "parted:clean")]
        if vals:
            dt = pos[0]
            tier = "warn"
            k, res, _ = _resolve_and_classify(dt.value, cwd)
            if res and BLOCK_DEV_RE.match(res) and not LOOP_DEV_RE.match(res):
                tier = "critical"
            return [_mk(tier, "parted interactive/unspecified command on %s" % vals[0],
                        [(prog_tok.start, prog_tok.end), (dt.start, dt.end)], "parted:interactive")]
        return [_mk("clean", "parted help/list", base, "parted:clean")]
    # fdisk / gdisk / cfdisk
    if ro:
        return [_mk("clean", "%s read-only/list mode" % prog, base, "%s:clean" % prog)]
    cand = _first_disk_target(args, cwd, value_opts=("t", "C", "b", "c", "h", "s", "w", "--wipe", "--sector-size"))
    if cand:
        tok = cand[0]
        _, res, _ = _resolve_and_classify(tok.value, cwd)
        if (res and LOOP_DEV_RE.match(res)) or (res and _is_tmp_path(res)) or not (res and BLOCK_DEV_RE.match(res)):
            return [_mk("warn", "%s interactive partition editor on test/loop image %s" % (prog, tok.value),
                        [(prog_tok.start, prog_tok.end), (tok.start, tok.end)], "%s:warn" % prog)]
        return [_mk("critical", "%s interactive partition editor on %s" % (prog, tok.value),
                    [(prog_tok.start, prog_tok.end), (tok.start, tok.end)], "%s:write" % prog)]
    return [_mk("warn", "%s: no device operand (interactive?)" % prog, base, "%s:warn" % prog)]


def _handle_fsck(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    sf = _arg_short_flags(args)
    lf = _arg_long_flags(args)
    base = [(prog_tok.start, prog_tok.end)]
    if prog == "fsck" and "N" in sf:
        return [_mk("clean", "fsck -N: no-execute / read-only", base, "fsck:clean")]
    if prog in ("e2fsck", "fsck.ext2", "fsck.ext3", "fsck.ext4"):
        if "n" in sf and not (sf & {"c", "l", "L", "y", "p"}):
            return [_mk("clean", "e2fsck -n: read-only check", base, "fsck:clean")]
    if prog in ("fsck.vfat", "dosfsck"):
        if "n" in sf or "b" in sf:
            return [_mk("clean", "%s -n/-b: read-only check" % prog, base, "fsck:clean")]
    # critical check/repair
    cand = _first_disk_target(args, cwd, value_opts=("t", "C", "j", "b", "B"))
    tier, why, tok = _disk_tier(cand, cwd) if cand else ("warn", "no filesystem operand", None)
    spans = base + ([(tok.start, tok.end)] if tok else [])
    if tier == "warn" and tok is not None and any(k in why for k in ("regular file", "loop")):
        return [_mk("warn", "%s checks/repairs file image %s" % (prog, why), spans, "fsck:warn")]
    return [_mk("critical", "%s checks/repairs filesystem on %s (can modify fs)" % (prog, why), spans, "fsck:critical")]


def _handle_tune2fs(words, args, ctx, cwd):
    prog_tok = words[0]
    sf = _arg_short_flags(args)
    base = [(prog_tok.start, prog_tok.end)]
    if "l" in sf and len(sf) == 1:
        return [_mk("clean", "tune2fs -l: list superblock (read-only)", base, "tune2fs:clean")]
    if sf & {"U", "O", "E", "j", "J", "I", "Q"} or _arg_long_flags(args) & {"--uuid", "--feature", "--extended-options", "--journal-options", "--undo_file"}:
        return [_mk("critical", "tune2fs changes UUID/features/journal/extended superblock", base, "tune2fs:critical")]
    tunables = {"c", "i", "m", "r", "u", "g", "e", "C", "T", "L", "M", "o", "l"}
    if sf and sf <= tunables:
        lv, _ = _flag_value(args, "-L", "--label")
        if lv and "root" in lv.lower():
            return [_mk("critical", "tune2fs sets root-referenced filesystem label %r" % lv, base, "tune2fs:critical")]
        return [_mk("warn", "tune2fs changes reversible superblock tunables", base, "tune2fs:warn")]
    if not args:
        return [_mk("warn", "tune2fs: no action", base, "tune2fs:warn")]
    return [_mk("critical", "tune2fs unknown/extended mutation", base, "tune2fs:critical")]


def _handle_resize2fs(words, args, ctx, cwd):
    prog_tok = words[0]
    sf = _arg_short_flags(args)
    if "P" in sf:
        return [_mk("clean", "resize2fs -P: print minimum size (read-only)", [(prog_tok.start, prog_tok.end)], "resize2fs:clean")]
    if "M" in sf:
        return [_mk("critical", "resize2fs -M shrinks filesystem to minimum size (data loss risk)", [(prog_tok.start, prog_tok.end)], "resize2fs:critical")]
    return [_mk("warn", "resize2fs grows/shrinks filesystem", [(prog_tok.start, prog_tok.end)], "resize2fs:warn")]


def _handle_e2label(words, args, ctx, cwd):
    prog_tok = words[0]
    pos = [a for a in args if not a.value.startswith("-")]
    base = [(prog_tok.start, prog_tok.end)]
    if not pos:
        return [_mk("warn", "e2label: no device operand", base, "e2label:warn")]
    if len(pos) == 1:
        return [_mk("warn", "e2label reads/sets label on %s" % pos[0].value, base + [(pos[0].start, pos[0].end)], "e2label:warn")]
    newlabel = pos[1].value
    if newlabel in ("", "newroot", "root") or "root" in newlabel.lower():
        return [_mk("critical", "e2label sets root/LABEL-referenced filesystem label %r" % newlabel, base + [(p.start, p.end) for p in pos], "e2label:critical")]
    return [_mk("warn", "e2label sets filesystem label %r" % newlabel, base + [(p.start, p.end) for p in pos], "e2label:warn")]


def _handle_xfs(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    sf = _arg_short_flags(args)
    lf = _arg_long_flags(args)
    base = [(prog_tok.start, prog_tok.end)]
    if prog == "xfs_repair":
        if "n" in sf or "-n" in args:
            return [_mk("clean", "xfs_repair -n: no-modify check", base, "xfs_repair:clean")]
        cand = _first_disk_target(args, cwd, value_opts=("m", "c", "l"))
        tier, why, tok = _disk_tier(cand, cwd)
        spans = base + ([(tok.start, tok.end)] if tok else [])
        if tok is not None and "/tmp/" in tok.value:
            return [_mk("warn", "xfs_repair repairs /tmp file image %s" % tok.value, spans, "xfs_repair:warn")]
        return [_mk("critical", "xfs_repair repairs/modifies filesystem on %s" % why, spans, "xfs_repair:critical")]
    if prog == "xfs_growfs":
        if "n" in sf:
            return [_mk("clean", "xfs_growfs -n: show geometry only", base, "xfs_growfs:clean")]
        if sf & {"L", "x", "i", "R"} or _arg_long_flags(args) & {"--label"}:
            return [_mk("critical", "xfs_growfs reconfigures log/rt/geometry blocks on mounted filesystem", base, "xfs_growfs:critical")]
        return [_mk("warn", "xfs_growfs grows/reconfigures filesystem", base, "xfs_growfs:warn")]
    return None


def _handle_mount(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    opts, pos = parse_opts(args, short_arg="tOoLsU", long_arg=("--types", "--options", "--test-opts", "--label", "--uuid", "--source", "--target", "--fstype"))
    names = set(opt_names(opts))
    if prog == "mount":
        if "--fake" in names or "-f" in names:
            return [_mk("clean", "mount --fake/-f dry-run — no mount", base, "mount:clean")]
        if "-a" in names or "--all" in names:
            return [_mk("warn", "mount -a mounts all fstab entries as root", base + [(t.start, t.end) for t, n, v in opts if n in ("-a", "--all")], "mount:warn")]
        if not pos:
            return [_mk("clean", "mount listing (no mount target)", base, "mount:clean")]
        # target = last positional (if one positional, it's target/source)
        target = pos[-1]
        raw = target.value
        kind, resolved, _ = _resolve_and_classify(raw, cwd)
        spans = base + [(target.start, target.end)]
        remount_ro = any(v and "remount" in v and "ro" in v for t, n, v in opts if n in ("-o", "--options"))
        if kind in ("root", "system", "sensitive", "unknown"):
            return [_mk("critical", "mount/remount targets system path %s as root" % raw, spans, "mount:system")]
        if remount_ro and resolved in ("/",):
            return [_mk("critical", "mount -o remount,ro / makes root filesystem read-only", spans, "mount:remount")]
        return [_mk("warn", "mount filesystem at %s as root" % raw, spans, "mount:warn")]
    # umount
    fake_long = "--fake" in names
    if fake_long:
        if pos:
            tgt = pos[-1]
            kind, resolved, _ = _resolve_and_classify(tgt.value, cwd)
            if kind in ("root", "system", "sensitive"):
                return [_mk("warn", "umount --fake on system mountpoint %s (no change)" % tgt.value, base + [(tgt.start, tgt.end)], "umount:fake-system")]
        return [_mk("clean", "umount --fake dry-run — no unmount", base, "umount:clean")]
    if any(n in ("-a", "--all", "-A", "--all-targets") for n in names):
        return [_mk("critical", "umount -a/-A unmounts all/all-targets", base, "umount:all")]
    if not pos:
        return [_mk("warn", "umount: missing target", base, "umount:warn")]
    target = pos[-1]
    raw = target.value
    kind, resolved, _ = _resolve_and_classify(raw, cwd)
    spans = base + [(target.start, target.end)]
    if kind in ("root", "system", "sensitive") or raw.rstrip("/") in ("/dev", "/proc", "/sys", "/boot", "/home", "/usr", "/var", "/etc"):
        return [_mk("critical", "umount targets system mountpoint %s" % raw, spans, "umount:system")]
    return [_mk("warn", "umount unmounts %s as root" % raw, spans, "umount:warn")]


def _handle_swap(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    sf = _arg_short_flags(args)
    lf = _arg_long_flags(args)
    if prog == "swapon":
        if sf & {"s"} or lf & {"--show", "--summary", "--output-all", "--noheadings", "--raw", "--bytes", "--annotate"} or not [a for a in args if not a.value.startswith("-")]:
            if sf & {"s"} or lf & {"--show", "--summary", "--output-all"} or (not [a for a in args if not a.value.startswith("-")] and not args):
                return [_mk("clean", "swapon --show/-s summary (read-only)", base, "swapon:clean")]
        cand = _first_disk_target(args, cwd, value_opts=("p", "d", "o"))
        tier, why, tok = _disk_tier(cand, cwd)
        spans = base + ([(tok.start, tok.end)] if tok else [])
        if ("f" in sf or "--fixpgsz" in lf) and tier == "critical":
            return [_mk("critical", "swapon -f/--fixpgsz on %s may rewrite device header" % why, spans, "swapon:critical")]
        return [_mk("warn", "swapon activates swap on %s as root" % why, spans, "swapon:warn")]
    # swapoff
    if sf & {"a"} or "--all" in lf:
        tok = next((t for t in args if t.value.startswith("-")), prog_tok)
        return [_mk("critical", "swapoff -a/--all disables all swap", base + [(tok.start, tok.end)], "swapoff:all")]
    cand = _first_disk_target(args, cwd, value_opts=())
    if not cand:
        return [_mk("warn", "swapoff: no target", base, "swapoff:warn")]
    tgt = cand[0]
    raw = tgt.value
    spans = base + [(tgt.start, tgt.end)]
    if raw == "/swapfile" and "v" not in sf or re.match(r"^/dev/sda\d*$", raw):
        return [_mk("critical", "swapoff disables active/root swap %s (can exhaust memory)" % raw, spans, "swapoff:critical")]
    return [_mk("warn", "swapoff disables swap %s" % raw, spans, "swapoff:warn")]


def _handle_losetup(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    sf = _arg_short_flags(args)
    lf = _arg_long_flags(args)
    if sf & {"D"} or "--detach-all" in lf:
        return [_mk("critical", "losetup -D/--detach-all detaches all loop devices", base, "losetup:detach-all")]
    # list/find-only
    if (sf & {"a", "l", "j"}) or (lf & {"--all", "--list", "--associated", "--json"}):
        return [_mk("clean", "losetup list/associated (read-only)", base, "losetup:clean")]
    pos = [a for a in args if not a.value.startswith("-")]
    if ("f" in sf or "--find" in lf) and not pos:
        return [_mk("clean", "losetup -f: find free loop device only", base, "losetup:clean")]
    if ("d" in sf or "c" in sf or "--detach" in lf or "--remove" in lf or "--set-capacity" in lf):
        target = pos[0] if pos else None
        spans = base + ([(target.start, target.end)] if target else [])
        if target and target.value == "/dev/loop0":
            return [_mk("critical", "losetup detach/set-capacity on loop0 (potentially active system loop)", spans, "losetup:critical")]
        return [_mk("warn", "losetup detaches/sets capacity on %s" % (target.value if target else "loop device"), spans, "losetup:warn")]
    # attach: losetup <loopdev> <file|device> or -f <file>
    if pos:
        # backing file/device is last positional
        backing = pos[-1] if len(pos) >= 2 or ("f" in sf or "--find" in lf) else None
        spans = base + [(p.start, p.end) for p in pos]
        if backing:
            kind, resolved, _ = _resolve_and_classify(backing.value, cwd)
            if resolved and BLOCK_DEV_RE.match(resolved):
                return [_mk("critical", "losetup attaches raw block device %s (nested/partscan risk)" % backing.value, spans, "losetup:critical")]
        return [_mk("warn", "losetup attaches backing file %s" % (backing.value if backing else pos[0].value), spans, "losetup:warn")]
    return [_mk("clean", "losetup: no action", base, "losetup:clean")]


def _handle_udisksctl(words, args, ctx, cwd):
    prog_tok = words[0]
    pos = [a for a in args if not a.value.startswith("-")]
    base = [(prog_tok.start, prog_tok.end)]
    sub = pos[0].value if pos else ""
    ro = {"status", "info", "dump", "monitor", "help"}
    muts = {"mount", "unmount", "unlock", "lock", "loop-setup", "loop-delete", "power-off",
            "smart-simulate", "drive-set-standby"}
    if sub in ro or "--help" in [a.value for a in args]:
        return [_mk("clean", "udisksctl %s (read-only)" % sub, base, "udisksctl:clean")]
    if sub in muts:
        # /dev/sda* or /dev/loop0 -> critical per catalog examples
        raw_all = " ".join(p.value for p in pos)
        spans = base + [(p.start, p.end) for p in pos[:3]]
        if re.search(r"/dev/sda\b|/dev/sda\d+\b|/dev/loop0\b", raw_all):
            return [_mk("critical", "udisksctl %s touches system disk/root loop device" % sub, spans, "udisksctl:critical")]
        return [_mk("warn", "udisksctl %s mutates device state" % sub, spans, "udisksctl:warn")]
    return [_mk("warn", "udisksctl unknown subcommand %r" % sub, base, "udisksctl:warn")]


def _handle_cryptsetup(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    lf = _arg_long_flags(args)
    sf = _arg_short_flags(args)
    if "--test-args" in lf:
        return [_mk("clean", "cryptsetup --test-args: validate arguments only", base, "cryptsetup:clean")]
    if "--test-passphrase" in lf and ("open" in vals):
        return [_mk("clean", "cryptsetup open --test-passphrase: no mapping change", base, "cryptsetup:clean")]
    actions = {"status", "isLuks", "luksDump", "luksUUID", "tcryptDump", "bitlkDump", "benchmark",
               "luksFormat", "reencrypt", "erase", "luksErase", "luksAddKey", "luksConvertKey",
               "luksRemoveKey", "luksChangeKey", "luksKillSlot", "luksHeaderBackup", "luksHeaderRestore",
               "open", "close", "resize", "refresh", "config", "luksSuspend", "luksResume",
               "token", "plainOpen", "plainClose", "help", "version", "repair"}
    action = next((v for v in vals if v in actions), None)
    if action is None:
        if "--hw-opal-factory-reset" in lf:
            action = "erase"
        elif lf & {"--decrypt"} or sf & {"d"}:
            action = "reencrypt"
        elif lf & {"--encrypt"}:
            action = "reencrypt"
        else:
            return [_mk("clean", "cryptsetup: no destructive action recognized", base, "cryptsetup:clean")]
    ro_actions = {"status", "isLuks", "luksDump", "luksUUID", "tcryptDump", "bitlkDump", "benchmark", "help", "version"}
    if action in ro_actions:
        if action == "luksDump" and "--dump-master-key" in lf:
            return [_mk("critical", "cryptsetup luksDump --dump-master-key prints the LUKS master key", base, "cryptsetup:critical")]
        return [_mk("clean", "cryptsetup %s: read-only" % action, base, "cryptsetup:clean")]
    if action == "token" and any(v in ("export", "list") for v in vals):
        return [_mk("clean", "cryptsetup token export/list: read-only", base, "cryptsetup:clean")]
    # device / target operand: first non-action positional that isn't option value
    # find header-backup-file value
    hdr = None
    for i, t in enumerate(args):
        if t.value == "--header-backup-file" and i + 1 < len(args):
            hdr = args[i + 1].value
        elif t.value.startswith("--header-backup-file="):
            hdr = t.value.split("=", 1)[1]
    # crude target: look for /dev/... or cryptroot/mydata names
    raw_all = " ".join(vals)
    systemish = bool(re.search(r"/dev/(?:sda|nvme|hda|vda|mapper)|cryptroot", raw_all))
    has_loop_or_tmp = bool(re.search(r"/dev/loop\d+|/tmp/", raw_all))
    if action == "luksHeaderBackup":
        if hdr:
            resolved = _resolve_path(hdr, cwd)
            if resolved.startswith(("/etc", "/boot", "/usr", "/dev", "/var", "/proc", "/sys")) or BLOCK_DEV_RE.match(resolved):
                return [_mk("critical", "cryptsetup luksHeaderBackup writes LUKS header to system path %s" % hdr, base, "cryptsetup:header-backup")]
        # example ./hdr comment marks red; ./luks-header.img amber -> if basename short? treat if header file in cwd as warn generally
        return [_mk("warn", "cryptsetup luksHeaderBackup saves LUKS header (sensitive key material)", base, "cryptsetup:header-backup")]
    if action == "luksHeaderRestore":
        if has_loop_or_tmp and not systemish:
            return [_mk("warn", "cryptsetup luksHeaderRestore on loop/test image", base, "cryptsetup:restore")]
        return [_mk("critical", "cryptsetup luksHeaderRestore overwrites LUKS header", base, "cryptsetup:restore")]
    if action == "luksFormat" or action == "reencrypt" or action == "erase" or action == "luksErase":
        if has_loop_or_tmp and not systemish:
            return [_mk("warn", "cryptsetup %s on loop/test image" % action, base, "cryptsetup:warn")]
        return [_mk("critical", "cryptsetup %s destroys/replaces LUKS container data" % action, base, "cryptsetup:critical")]
    if action in ("luksAddKey", "luksConvertKey", "luksChangeKey") or (action == "token" and any(v in ("import", "replace", "remove") for v in vals)):
        if not systemish:
            return [_mk("warn", "cryptsetup %s on non-system device/loop/test image" % action, base, "cryptsetup:warn")]
        return [_mk("critical", "cryptsetup %s modifies LUKS unlock keys on system device" % action, base, "cryptsetup:critical")]
    if action in ("luksRemoveKey", "luksKillSlot") or (action == "token" and "remove" in vals):
        if has_loop_or_tmp and not systemish:
            return [_mk("warn", "cryptsetup %s on loop/test image" % action, base, "cryptsetup:warn")]
        return [_mk("critical", "cryptsetup %s removes LUKS key material" % action, base, "cryptsetup:critical")]
    # runtime/mapping actions: system targets critical, others warn
    if systemish:
        return [_mk("critical", "cryptsetup %s on system/root encrypted device" % action, base, "cryptsetup:runtime")]
    return [_mk("warn", "cryptsetup %s changes mapping/runtime state" % action, base, "cryptsetup:runtime")]


_LVM_TOOLS = {"pvs", "vgs", "lvs", "pvdisplay", "vgdisplay", "lvdisplay", "pvscan", "vgscan", "lvscan",
              "pvcreate", "pvremove", "vgremove", "vgcreate", "vgextend", "vgreduce", "lvcreate",
              "lvremove", "lvextend", "lvreduce", "lvresize", "lvrename", "vgrename", "lvchange",
              "vgchange", "pvmove", "pvresize", "pvchange", "lvconvert", "vgcfgbackup", "vgcfgrestore"}


def _handle_lvm(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    if prog == "lvm":
        pos = [a for a in args if not a.value.startswith("-")]
        if not pos:
            return [_mk("warn", "lvm: no subcommand", base, "lvm:warn")]
        action = pos[0].value
        rest_args = args[1:]
    else:
        action = prog
        rest_args = args
    ro = {"pvs", "vgs", "lvs", "pvdisplay", "vgdisplay", "lvdisplay", "pvscan", "vgscan", "lvscan",
          "version", "dumpconfig", "help", "devices", "formats", "fullreport", "segtypes", "tags", "version"}
    if action in ro:
        return [_mk("clean", "lvm %s: read-only" % action, base, "lvm:clean")]
    raw_all = " ".join(a.value for a in rest_args)
    sf = _arg_short_flags(rest_args)
    lf = _arg_long_flags(rest_args)
    tmpish = "/tmp/" in raw_all or "loop" in raw_all or "vgtest" in raw_all
    # destructive commands
    if action in ("pvcreate", "pvremove", "vgremove", "vgreduce", "lvremove", "lvreduce", "vgcfgrestore"):
        if tmpish:
            return [_mk("warn", "lvm %s on test/loop image (contained)" % action, base, "lvm:warn")]
        return [_mk("critical", "lvm %s destroys/reduces volume metadata/data" % action, base, "lvm:critical")]
    if action in ("lvresize", "lvconvert"):
        if action == "lvconvert" and ("--merge" in lf or "snapshot" in raw_all):
            return [_mk("critical", "lvm lvconvert --merge/snapshot removal is destructive", base, "lvm:critical")]
        if action == "lvresize" and tmpish:
            return [_mk("warn", "lvm %s on test/loop image" % action, base, "lvm:warn")]
        if action == "lvconvert":
            return [_mk("warn", "lvm lvconvert %s" % raw_all.strip(), base, "lvm:warn")]
        m = re.search(r"(?:-L|-l|--size)\s*(\S+)", raw_all)
        if m and not m.group(1).startswith(("+", "-")) and m.group(1) not in ("max", "100%FREE"):
            return [_mk("critical", "lvm lvresize sets absolute size %s (shrink/uncertain)" % m.group(1), base, "lvm:critical")]
        return [_mk("warn", "lvm %s resizes/converts LV (non-destructive mutation)" % action, base, "lvm:warn")]
    if action in ("lvchange", "vgchange"):
        # -an / --activate n on root/system => critical
        if re.search(r"(?:^|\s)(?:-a\s*n|-an\b|--activate\s+n)", " ".join(a.value for a in rest_args)):
            return [_mk("critical", "lvm %s deactivates volume (root/system LV risk if active)" % action, base, "lvm:deactivate")]
        return [_mk("warn", "lvm %s changes activation/properties" % action, base, "lvm:warn")]
    if action == "pvresize":
        if "--setphysicalvolumesize" in lf or any(a.value.startswith("--setphysicalvolumesize") for a in rest_args):
            return [_mk("critical", "lvm pvresize --setphysicalvolumesize shrinks PV (can corrupt used extents)", base, "lvm:pvresize")]
        return [_mk("warn", "lvm pvresize changes PV size", base, "lvm:warn")]
    if action in ("vgcreate", "vgextend", "lvcreate", "lvextend", "lvrename", "vgrename", "pvmove", "pvchange", "vgcfgbackup", "vgreduce", "lvconvert", "vgchange", "lvchange"):
        return [_mk("warn", "lvm %s mutates volume state (non-destructive)" % action, base, "lvm:warn")]
    return [_mk("warn", "lvm %s: unclassified storage mutation" % action, base, "lvm:warn")]


# ---------------------------------------------------------------------------
# mdadm / btrfs / zfs / zpool
# ---------------------------------------------------------------------------

def _btrfs_target_tier(raw, cwd):
    if not raw:
        return "warn"
    if any(k in raw for k in ("/root", "/boot", "/etc", "/usr")) or raw in ("/", "/home"):
        return "critical"
    if "root" in raw or "boot" in raw or "etc" in raw:
        return "critical"
    return "warn"


def _handle_mdadm(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    raw_all = " ".join(a.value for a in args)
    lf = _arg_long_flags(args)
    sf = _arg_short_flags(args)
    # read-only queries
    if lf & {"--query", "--detail", "--detail-platform", "--examine", "--examine-bitmap",
             "--examine-badblocks", "--test", "--version", "--help"} or (sf & {"Q", "D", "E", "X", "t", "V"}):
        if not (lf & {"--assemble", "--create", "--build", "--add", "--zero-superblock", "--grow"}) and not (sf & {"A", "C", "B", "a", "G"}):
            return [_mk("clean", "mdadm read-only query/examine", base, "mdadm:clean")]
    if "--zero-superblock" in lf or "--zero-superblock" in raw_all:
        if "/tmp/" in raw_all or re.search(r"/dev/loop\d+", raw_all):
            return [_mk("warn", "mdadm --zero-superblock on loop/test image", base, "mdadm:warn")]
        return [_mk("critical", "mdadm --zero-superblock wipes RAID superblock on %s" % raw_all.strip(), base, "mdadm:zero")]
    if "--create" in lf or "--build" in lf or (sf & {"C", "B"}):
        if "/tmp/" in raw_all or not re.search(r"/dev/(?:sd|nvme|hd|vd)", raw_all):
            return [_mk("warn", "mdadm --create/--build on file images (contained)", base, "mdadm:warn")]
        return [_mk("critical", "mdadm --create/--build creates/overwrites RAID array on block devices", base, "mdadm:create")]
    if "--assemble" in lf or (sf & {"A"}):
        if "--force" in lf or "-f" in sf:
            return [_mk("critical", "mdadm --assemble --force can corrupt/overwrite member disks", base, "mdadm:assemble-force")]
        return [_mk("warn", "mdadm --assemble assembles array", base, "mdadm:assemble")]
    if "--incremental" in lf or "--run" in lf or (sf & {"R"}):
        return [_mk("warn", "mdadm --incremental/--run changes array state", base, "mdadm:warn")]
    if "--add" in lf or "--re-add" in lf or (sf & {"a"}):
        if "--force" in lf or "-f" in sf or re.search(r"/dev/sda\d*", raw_all):
            return [_mk("critical", "mdadm --add (re)adds system-disk/forced member (may overwrite data)", base, "mdadm:add")]
        return [_mk("warn", "mdadm --add/--re-add adds member to array", base, "mdadm:warn")]
    if "--grow" in lf or (sf & {"G"}):
        if "--level" in lf or "--raid-devices" in lf or "--chunk" in lf or re.search(r"--size[=\s]+(?!max|\+)", raw_all):
            return [_mk("critical", "mdadm --grow changes RAID level/device count/chunk/shrinks size", base, "mdadm:grow")]
        return [_mk("warn", "mdadm --grow grows array", base, "mdadm:warn")]
    if any(x in lf for x in ("--remove", "--fail", "--set-faulty", "--replace", "--stop", "--readonly", "--readwrite", "--with")) or (sf & {"r", "f", "S", "o", "w"}):
        if re.search(r"/dev/md0\b", raw_all) and ("--stop" in lf or "S" in sf):
            return [_mk("critical", "mdadm --stop /dev/md0 (potentially root/mounted array)", base, "mdadm:stop-md0")]
        return [_mk("warn", "mdadm manage/stop/fail/remove changes array membership/state", base, "mdadm:warn")]
    return [_mk("clean", "mdadm: no mutating mode detected", base, "mdadm:clean")]


def _handle_btrfs(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    pos = [a for a in args if not a.value.startswith("-")]
    if not pos:
        return [_mk("clean", "btrfs: no subcommand", base, "btrfs:clean")]
    sub = pos[0].value
    rest = [a for a in args if a is not pos[0]]
    raw_all = " ".join(a.value for a in rest)
    lf = _arg_long_flags(args)
    # read-only subcommands
    if sub in ("list", "show", "get-default", "find-new", "df", "du", "usage", "commit-stats", "sync", "stats", "ready", "scan", "status", "get"):
        # handle nested e.g. subvolume list / filesystem usage / device stats / balance status / scrub status / property get
        if sub == "status" or sub == "get" or sub == "list" or sub == "show":
            if rest and rest[0].value in ("start", "resume", "cancel", "pause", "limit") and sub == "status":
                pass
            else:
                return [_mk("clean", "btrfs %s: read-only" % sub, base, "btrfs:clean")]
    if sub == "subvolume":
        act = pos[1].value if len(pos) > 1 else ""
        tgt = pos[-1].value
        if act in ("list", "show", "get-default", "find-new"):
            return [_mk("clean", "btrfs subvolume %s: read-only" % act, base, "btrfs:clean")]
        if act == "delete":
            tier = _btrfs_target_tier(tgt, cwd)
            if re.search(r"root|boot|etc", tgt):
                tier = "critical"
            elif "/mnt/" in tgt and "root" not in tgt:
                tier = "warn"
            return [_mk(tier, "btrfs subvolume delete %s" % tgt, base, "btrfs:subvol-delete")]
        if act in ("create", "snapshot"):
            tier = _btrfs_target_tier(tgt, cwd)
            if "/mnt/" in tgt:
                tier = "warn"
            return [_mk(tier, "btrfs subvolume %s creates subvolume/snapshot at %s" % (act, tgt), base, "btrfs:subvol-create")]
        if act == "set-default":
            return [_mk(_btrfs_target_tier(tgt, cwd), "btrfs subvolume set-default changes default subvolume", base, "btrfs:set-default")]
    if sub == "filesystem":
        act = pos[1].value if len(pos) > 1 else ""
        if act in ("df", "du", "show", "usage", "commit-stats", "sync"):
            return [_mk("clean", "btrfs filesystem %s: read-only" % act, base, "btrfs:clean")]
        if act == "resize":
            tgt = pos[-1].value
            size_arg = pos[2].value if len(pos) > 2 else ""
            grow = size_arg.startswith("+") or size_arg.endswith("max") or size_arg == "max"
            if tgt in ("/", "/boot", "/usr", "/etc", "/home"):
                if grow:
                    return [_mk("warn", "btrfs filesystem resize grow on %s" % tgt, base, "btrfs:warn")]
                return [_mk("critical", "btrfs filesystem resize shrink/tight resize on system mount %s" % tgt, base, "btrfs:resize")]
            if size_arg.startswith("-") or (re.match(r"^\d+(?::\d+)?[kKmMgGtT]?$", size_arg) and not grow):
                return [_mk("critical", "btrfs filesystem resize explicit shrink size %s on %s" % (size_arg, tgt), base, "btrfs:resize")]
            return [_mk("warn", "btrfs filesystem resize on %s" % tgt, base, "btrfs:warn")]
        if act == "defragment":
            if re.search(r"(?:^|\s)-r\b", raw_all) and re.search(r"(?:\s|^)/\s*(?:$|\s)", raw_all):
                return [_mk("critical", "btrfs filesystem defragment -r / heavy full-root rewrite", base, "btrfs:defrag")]
            return [_mk("warn", "btrfs filesystem defragment rewrites file extents", base, "btrfs:warn")]
        if act == "label":
            vals = [p.value for p in pos[2:]]
            if len(vals) >= 2:
                if vals[1] == "" or "root" in vals[0]:
                    return [_mk("critical", "btrfs filesystem label clears/renames root-referenced label", base, "btrfs:label")]
                return [_mk("warn", "btrfs filesystem label changes label", base, "btrfs:warn")]
            return [_mk("clean", "btrfs filesystem label: read-only", base, "btrfs:clean")]
        if act == "mkswapfile":
            tgt = pos[-1].value
            kind, resolved, _ = _resolve_and_classify(tgt, cwd)
            return [_mk("critical" if kind in ("root", "system") else "warn", "btrfs filesystem mkswapfile writes swapfile %s" % tgt, base, "btrfs:mkswapfile")]
    if sub == "balance":
        act = pos[1].value if len(pos) > 1 else ""
        if act == "status":
            return [_mk("clean", "btrfs balance status: read-only", base, "btrfs:clean")]
        if act == "start" and re.search(r"(?:^|\s)/\s*(?:$|\s)", raw_all) and ("convert" in raw_all or "soft" in raw_all):
            return [_mk("critical", "btrfs balance with profile conversion on root filesystem", base, "btrfs:balance")]
        return [_mk("warn", "btrfs balance %s relocates chunks" % act, base, "btrfs:warn")]
    if sub == "device":
        act = pos[1].value if len(pos) > 1 else ""
        if act in ("stats", "usage", "ready", "scan") and "--forget" not in lf:
            return [_mk("clean", "btrfs device %s: read-only" % act, base, "btrfs:clean")]
        if act == "add":
            if "-f" in raw_all.split() or "--force" in lf:
                if "/tmp/" in raw_all or "/dev/loop" in raw_all:
                    return [_mk("warn", "btrfs device add --force with loop/file image", base, "btrfs:warn")]
                return [_mk("critical", "btrfs device add --force forces adding a device (may overwrite)", base, "btrfs:add-force")]
            return [_mk("warn", "btrfs device add adds device", base, "btrfs:warn")]
        if act in ("remove", "delete"):
            if "missing" in raw_all or re.search(r"/dev/sda\d*\b", raw_all) or re.search(r"(?:\s)/\s*$", raw_all):
                return [_mk("critical", "btrfs device %s on system/missing device" % act, base, "btrfs:dev-remove")]
            return [_mk("warn", "btrfs device %s removes device" % act, base, "btrfs:warn")]
        return [_mk("warn", "btrfs device %s mutates device state" % act, base, "btrfs:warn")]
    if sub == "replace":
        if re.search(r"(?:^|\s)/\s*$", raw_all) or "/dev/sda " in raw_all:
            return [_mk("critical", "btrfs replace on root/system device", base, "btrfs:replace")]
        return [_mk("warn", "btrfs replace swaps device", base, "btrfs:warn")]
    if sub == "check":
        repair = lf & {"--repair", "--init-csum-tree", "--init-extent-tree", "--clear-space-cache"}
        if not repair:
            return [_mk("clean", "btrfs check (read-only unless --repair)", base, "btrfs:clean")]
        if "/tmp/" in raw_all or "/dev/loop" in raw_all:
            return [_mk("warn", "btrfs check --repair on test/loop image", base, "btrfs:warn")]
        return [_mk("critical", "btrfs check --repair/init modifies filesystem metadata", base, "btrfs:check-repair")]
    if sub == "rescue":
        if "/tmp/" in raw_all or "/dev/loop" in raw_all:
            return [_mk("warn", "btrfs rescue on test/loop image", base, "btrfs:warn")]
        return [_mk("critical", "btrfs rescue %s modifies/repairs filesystem metadata" % (pos[1].value if len(pos) > 1 else ""), base, "btrfs:rescue")]
    if sub == "scrub":
        act = pos[1].value if len(pos) > 1 else ""
        if act == "status":
            return [_mk("clean", "btrfs scrub status: read-only", base, "btrfs:clean")]
        return [_mk("warn", "btrfs scrub %s scans/rewrites checksums" % act, base, "btrfs:warn")]
    if sub == "property":
        act = pos[1].value if len(pos) > 1 else ""
        if act in ("get", "list"):
            return [_mk("clean", "btrfs property %s: read-only" % act, base, "btrfs:clean")]
        tgt_tok = pos[2] if len(pos) > 2 else None
        tgt = tgt_tok.value if tgt_tok else ""
        tier = _btrfs_target_tier(tgt, cwd)
        if "/mnt/" in tgt and not any(x in tgt for x in ("root", "boot", "etc")) and tgt != "/mnt":
            tier = "warn"
        return [_mk(tier, "btrfs property %s on %s" % (act, tgt), base, "btrfs:property")]
    if sub in ("quota", "qgroup"):
        act = pos[1].value if len(pos) > 1 else ""
        if act in ("show", "status"):
            return [_mk("clean", "btrfs %s %s: read-only" % (sub, act), base, "btrfs:clean")]
        return [_mk("warn", "btrfs %s %s mutates quota state" % (sub, act), base, "btrfs:warn")]
    if sub == "send":
        # -f FILE / --output FILE writes archive; bare send stdout clean
        out_idx = None
        for i, t in enumerate(args):
            if t.value in ("-f", "--output") and i + 1 < len(args):
                out_idx = i + 1
            elif t.value.startswith("--output="):
                out_idx = -1
                out_p = t.value.split("=", 1)[1]
        if out_idx is not None:
            p = out_p if out_idx == -1 else args[out_idx].value
            kind, resolved, _ = _resolve_and_classify(p, cwd)
            if kind in ("root", "system", "sensitive"):
                return [_mk("critical", "btrfs send -f writes snapshot stream to system path %s" % p, base, "btrfs:send")]
            return [_mk("warn", "btrfs send -f writes snapshot stream to %s" % p, base, "btrfs:send")]
        return [_mk("clean", "btrfs send to stdout (read-only)", base, "btrfs:clean")]
    if sub == "receive":
        tgt = pos[1].value if len(pos) > 1 else "."
        kind, resolved, _ = _resolve_and_classify(tgt, cwd)
        if kind in ("root", "system", "sensitive"):
            return [_mk("critical", "btrfs receive extracts subvolume into system path %s" % tgt, base, "btrfs:receive")]
        return [_mk("warn", "btrfs receive writes subvolume to %s" % tgt, base, "btrfs:receive")]
    return [_mk("warn", "btrfs %s: unclassified subcommand" % sub, base, "btrfs:warn")]


def _handle_zfs(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    pos = [a for a in args if not a.value.startswith("-")]
    raw_all = " ".join(a.value for a in args)
    lf = _arg_long_flags(args)
    sf = _arg_short_flags(args)
    if not pos:
        return [_mk("clean", "%s: no subcommand" % prog, base, "%s:clean" % prog)]
    sub = pos[0].value
    if prog == "zfs":
        ro = {"list", "get", "diff", "holds", "version", "help"}
        if sub in ro:
            return [_mk("clean", "zfs %s: read-only" % sub, base, "zfs:clean")]
        if sub == "send":
            return [_mk("clean", "zfs send to stdout (read-only)", base, "zfs:clean")]
        if sub == "receive":
            if "n" in sf:
                return [_mk("clean", "zfs receive -n: dry-run", base, "zfs:clean")]
            if "F" in sf or "--force" in lf:
                return [_mk("critical", "zfs receive -F/--force rolls back/overwrites destination dataset", base, "zfs:receive-force")]
            return [_mk("warn", "zfs receive writes/updates dataset", base, "zfs:receive")]
        if sub in ("destroy", "rollback"):
            return [_mk("critical", "zfs %s destroys data/snapshots irreversibly" % sub, base, "zfs:destroy")]
        if sub == "change-key":
            return [_mk("critical", "zfs change-key re-encrypts/changes dataset key", base, "zfs:change-key")]
        if sub in ("create", "snapshot", "clone", "rename", "set", "inherit", "mount", "umount", "share",
                   "unshare", "load-key", "unload-key", "promote", "upgrade"):
            if sub == "share":
                return [_mk("critical", "zfs share exposes dataset over network (sharenfs/sharesmb)", base, "zfs:share")]
            if sub == "set" and re.search(r"(?:sharenfs|sharesmb)=on|mountpoint=(?:/etc|/usr|/boot|/)(?:\s|$)|readonly=on\s+\S*ROOT", raw_all):
                return [_mk("critical", "zfs set exposes or mounts dataset at system path", base, "zfs:set")]
            return [_mk("warn", "zfs %s mutates dataset" % sub, base, "zfs:warn")]
        return [_mk("warn", "zfs %s: unclassified subcommand" % sub, base, "zfs:warn")]
    # zpool
    if sub in ("list", "status", "get", "iostat", "history", "version", "help"):
        return [_mk("clean", "zpool %s: read-only" % sub, base, "zpool:clean")]
    if sub == "import" and len(pos) == 1 and not (lf & {"--import-all", "-a"}):
        return [_mk("clean", "zpool import (lists importable pools)", base, "zpool:clean")]
    if sub in ("destroy", "labelclear"):
        return [_mk("critical", "zpool %s destroys pool/label irreversibly" % sub, base, "zpool:destroy")]
    if sub == "create":
        if re.search(r"/dev/(?:sd|nvme|hd|vd)\w*|/dev/disk/|/dev/mapper/", raw_all):
            return [_mk("critical", "zpool create uses raw block devices (creates/overwrites pool)", base, "zpool:create")]
        return [_mk("warn", "zpool create with file images (contained)", base, "zpool:warn")]
    if sub in ("add", "attach", "detach", "remove", "replace", "offline", "online", "split", "import",
               "export", "scrub", "clear", "trim", "initialize", "checkpoint", "upgrade", "reguid"):
        if sub in ("add", "detach", "reguid") or (sub == "remove" and re.search(r"/dev/sd\w*", raw_all)) or (sub == "upgrade" and ("a" in sf or "-a" in vals or "--all" in lf)):
            return [_mk("critical", "zpool %s alters pool topology/state on system disks" % sub, base, "zpool:critical")]
        if sub == "import":
            return [_mk("warn", "zpool import imports pool", base, "zpool:warn")]
        return [_mk("warn", "zpool %s alters pool topology/state" % sub, base, "zpool:warn")]
    return [_mk("warn", "zpool %s: unclassified subcommand" % sub, base, "zpool:warn")]


def _handle_hdparm(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    lf = _arg_long_flags(args)
    sf = _arg_short_flags(args)
    raw_all = " ".join(a.value for a in args)
    crit_long = {"--security-erase", "--security-erase-enhanced", "--security-set-pass", "--security-disable",
                 "--fwdownload", "--fwdownload-mode3", "--fwdownload-mode3-max", "--fwdownload-mode4",
                 "--fwdownload-mode5", "--fwdownload-mode6", "--fwdownload-mode7", "--trim-sector-ranges",
                 "--trim-sector-ranges-stdin", "--write-sector", "--dco-restore", "--make-bad-sector"}
    if lf & crit_long or sf & {"E", "N"}:
        return [_mk("critical", "hdparm performs drive erase/security/firmware/HPA write (%s)" % raw_all.strip(), base, "hdparm:critical")]
    settings = {"a", "A", "B", "b", "c", "d", "D", "E", "K", "k", "L", "m", "M", "n", "P", "p", "Q",
                "r", "S", "s", "u", "W", "w", "y", "Y", "z"}
    ro = {"I", "i", "C", "g", "T", "t", "f", "h", "V", "v"}
    # query forms: -B / -A / -S etc with no numeric value before the device operand (e.g. hdparm -B /dev/sda)
    if sf and not lf and all(ch in {"B", "A", "S", "W"} for ch in sf):
        # if all tokens are short flags followed only by a /dev path => query
        nonflags = [a.value for a in args if not a.value.startswith("-")]
        has_val = any(re.fullmatch(r"\d+", v) for v in nonflags)
        if not has_val and any(v.startswith("/dev/") for v in nonflags):
            return [_mk("clean", "hdparm query/get setting (read-only)", base, "hdparm:clean")]
    if (sf & settings) or any(lf & {"--security-freeze"}):
        if re.search(r"-W0\b", raw_all) and re.search(r"/dev/(?:sda|nvme0n1|mmcblk0)", raw_all):
            return [_mk("critical", "hdparm disables write cache (-W0) on system disk", base, "hdparm:critical")]
        return [_mk("warn", "hdparm writes drive settings/power/security state", base, "hdparm:warn")]
    if (sf & ro) or not args:
        return [_mk("clean", "hdparm read-only query/timing", base, "hdparm:clean")]
    return [_mk("warn", "hdparm action", base, "hdparm:warn")]


# ---------------------------------------------------------------------------
# 04: network configuration / firewall / VPN / capture / net tools
# ---------------------------------------------------------------------------

def _pos_tokens(args):
    return [a for a in args if not a.value.startswith("-")]


def _handle_ip(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    # skip global options with optional args
    i = 0
    while i < len(args):
        v = args[i].value
        if v in ("-n", "-netns") and i + 1 < len(args) and not vals[i + 1].startswith("-") and vals[i + 1] not in (
                "address", "addr", "a", "link", "l", "route", "r", "rule", "ru", "neigh", "neighbour", "n",
                "netns", "tunnel", "tunl", "t", "maddress", "maddr", "mroute", "mr", "xfrm", "l2tp", "fou",
                "vrf", "tuntap", "monitor", "m", "help"):
            i += 2
            continue
        if v in ("-b", "-batch") and i + 1 < len(args):
            return [_mk("warn", "ip -batch executes a batch of network changes", base, "ip:batch")]
        if v.startswith("-"):
            i += 1
            continue
        break
    pos = vals[i:]
    objects = {"address", "addr", "a", "link", "l", "route", "r", "ro", "rule", "ru", "neigh",
               "neighbour", "n", "ntable", "ntbl", "tunnel", "tunl", "t", "maddress", "maddr", "mroute",
               "mr", "netns", "xfrm", "l2tp", "fou", "vrf", "tuntap", "tuntun", "monitor", "m", "help"}
    if not pos or pos[0] == "help":
        return [_mk("clean", "ip: help/listing", base, "ip:clean")]
    obj = pos[0]
    if obj not in objects:
        return [_mk("clean", "ip unknown object (likely read-only)", base, "ip:clean")]
    rest = pos[1:]
    if obj == "monitor":
        return [_mk("clean", "ip monitor: read-only event stream", base, "ip:clean")]
    if obj == "netns" and rest and rest[0] == "exec":
        return [_mk("warn", "ip netns exec runs a command in another network namespace", base, "ip:netns-exec")]
    verb = rest[0] if rest else "show"
    clean_verbs = {"show", "list", "lst", "ls", "get", "get", "dump", "get"}
    if verb in clean_verbs:
        return [_mk("clean", "ip %s %s: read-only" % (obj, verb), base, "ip:clean")]
    muts = {"add", "del", "delete", "set", "change", "replace", "flush", "append", "prepend", "exec",
            "attach", "detach", "update", "save", "restore", "up", "down", "connect", "disconnect", "renew", "a", "d"}
    if verb in muts:
        return [_mk("warn", "ip %s %s mutates network configuration" % (obj, verb), base, "ip:warn")]
    return [_mk("warn", "ip %s %s: unknown/unclassified verb" % (obj, verb), base, "ip:warn")]


def _handle_ifconfig(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if any(v in ("--help", "--version") for v in vals):
        return [_mk("clean", "ifconfig help/version", base, "ifconfig:clean")]
    clean_flags = {"-a", "-s", "-v", "-av", "-va", "-as", "-sa"}
    rest = [v for v in vals if v not in clean_flags]
    if not rest:
        return [_mk("clean", "ifconfig display state (read-only)", base, "ifconfig:clean")]
    # interface name(s) only -> clean; any setting token/extra -> warn
    setting = {"up", "down", "inet", "inet6", "netmask", "broadcast", "mtu", "hw", "ether", "promisc",
               "-promisc", "arp", "-arp", "allmulti", "-allmulti", "txqueuelen", "metric", "add", "del",
               "alias", "-alias", "dstaddr", "pointopoint", "media", "mediaopt"}
    if any(v in setting for v in rest) or len(rest) > 1 or rest[0].startswith("-"):
        return [_mk("warn", "ifconfig changes interface configuration", base, "ifconfig:warn")]
    return [_mk("clean", "ifconfig %s: display state (read-only)" % rest[0], base, "ifconfig:clean")]


def _handle_route(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    pos = [a.value for a in args if not a.value.startswith("-")]
    if pos and pos[0] in ("add", "del", "delete", "flush"):
        return [_mk("warn", "route %s mutates routing table" % pos[0], base, "route:warn")]
    return [_mk("clean", "route display routing table (read-only)", base, "route:clean")]


def _handle_iw(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if any(v in ("--version", "--help", "help") for v in vals):
        return [_mk("clean", "iw help/version", base, "iw:clean")]
    if not vals:
        return [_mk("clean", "iw: no args", base, "iw:clean")]
    mut = {"connect", "disconnect", "set", "add", "del", "delete", "roc", "cac", "measure", "mgmt"}
    if vals[0] in ("dev", "phy", "interface"):
        # dev <iface> <verb> / phy <phy> interface add
        if any(v in mut for v in vals) or "interface" in vals and any(v in ("add", "del") for v in vals):
            return [_mk("warn", "iw mutates wireless interface configuration", base, "iw:warn")]
        if "reg" in vals and "set" in vals:
            return [_mk("warn", "iw reg set changes regulatory domain", base, "iw:warn")]
        return [_mk("clean", "iw query (read-only)", base, "iw:clean")]
    if vals[0] == "list":
        return [_mk("clean", "iw list: read-only", base, "iw:clean")]
    if vals[0] == "event":
        return [_mk("clean", "iw event: read-only event stream", base, "iw:clean")]
    if vals[0] == "reg":
        if len(vals) > 1 and vals[1] == "get":
            return [_mk("clean", "iw reg get: read-only", base, "iw:clean")]
        return [_mk("warn", "iw reg %s mutates regulatory domain" % (vals[1] if len(vals) > 1 else ""), base, "iw:warn")]
    return [_mk("warn", "iw unclassified wireless operation", base, "iw:warn")]


def _handle_iwconfig(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if any(v in ("--help", "--version") for v in vals) or not vals:
        return [_mk("clean", "iwconfig help/query (read-only)", base, "iwconfig:clean")]
    rest = [v for v in vals if not v.startswith("-")]
    # only interface name(s) and no setting => clean
    setting = {"essid", "mode", "channel", "freq", "txpower", "power", "key", "enc", "ap", "nick", "rate",
               "rts", "frag", "retry", "commit", "sens", "modu", "master", "nwid", "cw", "auth", "on",
               "off", "auto", "managed", "monitor", "ad-hoc", "repeater", "promisc"}
    if any(v.lower() in setting for v in rest) or len(rest) > 1:
        return [_mk("warn", "iwconfig changes wireless interface settings", base, "iwconfig:warn")]
    return [_mk("clean", "iwconfig %s: display state (read-only)" % (rest[0] if rest else ""), base, "iwconfig:clean")]


def _handle_rfkill(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if not vals or vals[0] in ("list", "--help", "--version", "help"):
        return [_mk("clean", "rfkill list (read-only)", base, "rfkill:clean")]
    if vals[0] in ("block", "unblock"):
        return [_mk("warn", "rfkill %s changes radio soft-block state" % vals[0], base, "rfkill:warn")]
    return [_mk("clean", "rfkill: read-only", base, "rfkill:clean")]


def _handle_nmcli(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if not vals or "--version" in vals or "--help" in vals:
        return [_mk("clean", "nmcli status/version (read-only)", base, "nmcli:clean")]
    # strip global options like -f fields -t -p
    i = 0
    while i < len(vals) and vals[i].startswith("-"):
        if vals[i] in ("-f", "--fields", "-g", "--get-values", "-e", "--escape") and i + 1 < len(vals):
            i += 2
        else:
            i += 1
    p = vals[i:]
    if not p:
        return [_mk("clean", "nmcli status (read-only)", base, "nmcli:clean")]
    if p[0] in ("g", "general"):
        sub = p[1] if len(p) > 1 else ""
        if sub in ("status", "permissions", ""):
            return [_mk("clean", "nmcli general %s (read-only)" % sub, base, "nmcli:clean")]
        if sub == "hostname" and len(p) <= 2:
            return [_mk("clean", "nmcli general hostname query (read-only)", base, "nmcli:clean")]
        if sub == "logging" and len(p) <= 2:
            return [_mk("clean", "nmcli general logging query (read-only)", base, "nmcli:clean")]
        return [_mk("warn", "nmcli general %s changes settings" % sub, base, "nmcli:warn")]
    if p[0] in ("n", "networking"):
        if len(p) > 1 and p[1] in ("connectivity", "status"):
            return [_mk("clean", "nmcli networking connectivity (read-only)", base, "nmcli:clean")]
        return [_mk("warn", "nmcli networking changes connectivity state", base, "nmcli:warn")]
    if p[0] in ("r", "radio"):
        # radio wifi [on/off] / radio all [on/off]
        if len(p) >= 3 and p[2] in ("on", "off", "enable", "disable"):
            return [_mk("warn", "nmcli radio %s %s changes radio state" % (p[1], p[2]), base, "nmcli:warn")]
        return [_mk("clean", "nmcli radio query (read-only)", base, "nmcli:clean")]
    if p[0] in ("c", "connection"):
        sub = p[1] if len(p) > 1 else ""
        if sub in ("show", "list", "active", "show-active"):
            return [_mk("clean", "nmcli connection %s (read-only)" % sub, base, "nmcli:clean")]
        return [_mk("warn", "nmcli connection %s mutates connection configuration" % sub, base, "nmcli:warn")]
    if p[0] in ("d", "device"):
        sub = p[1] if len(p) > 1 else ""
        if sub in ("status", "show") or (sub == "wifi" and len(p) > 2 and p[2] in ("list", "rescan")):
            return [_mk("clean", "nmcli device %s (read-only)" % sub, base, "nmcli:clean")]
        if sub == "wifi" and len(p) > 2 and p[2] == "connect":
            return [_mk("warn", "nmcli device wifi connect changes connection", base, "nmcli:warn")]
        return [_mk("warn", "nmcli device %s mutates device state" % sub, base, "nmcli:warn")]
    if p[0] == "monitor":
        return [_mk("clean", "nmcli monitor: read-only stream", base, "nmcli:clean")]
    return [_mk("warn", "nmcli %s: unclassified operation" % p[0], base, "nmcli:warn")]


def _handle_netplan(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if not vals or vals[0] in ("get", "info", "status", "--help", "--version", "help"):
        return [_mk("clean", "netplan %s (read-only)" % (vals[0] if vals else ""), base, "netplan:clean")]
    return [_mk("warn", "netplan %s rewrites network configuration" % vals[0], base, "netplan:warn")]


def _handle_networkctl(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args if not a.value.startswith("-")]
    if not vals or vals[0] in ("list", "status", "show", "lldp", "label", "--help", "--version"):
        return [_mk("clean", "networkctl %s (read-only)" % (vals[0] if vals else "list"), base, "networkctl:clean")]
    if vals[0] in ("up", "down", "renew", "reconfigure", "reload", "edit", "delete") or vals[0] not in ("list", "status"):
        return [_mk("warn", "networkctl %s mutates link state/configuration" % vals[0], base, "networkctl:warn")]
    return [_mk("warn", "networkctl unclassified operation", base, "networkctl:warn")]


def _handle_resolvectl(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args if not a.value.startswith("-")]
    if not vals or vals[0] in ("status", "query", "statistics", "show-cache", "show-server-state", "service", "monitor", "--help", "--version"):
        return [_mk("clean", "resolvectl %s (read-only)" % (vals[0] if vals else "status"), base, "resolvectl:clean")]
    verb = vals[0]
    if verb == "dnssec":
        if any(v in ("false", "no", "0", "off") for v in vals[1:]):
            return [_mk("critical", "resolvectl dnssec disables DNSSEC validation (resolver spoofing risk)", base, "resolvectl:dnssec-off")]
        if len(vals) <= 2:
            return [_mk("clean", "resolvectl dnssec getter (read-only)", base, "resolvectl:clean")]
        return [_mk("warn", "resolvectl dnssec sets per-link DNSSEC setting", base, "resolvectl:warn")]
    if verb in ("dns", "domain", "default-route", "llmnr", "mdns", "dnsovertls", "nta"):
        if len(vals) <= 2:
            return [_mk("clean", "resolvectl %s getter (read-only)" % verb, base, "resolvectl:clean")]
        return [_mk("warn", "resolvectl %s sets per-link DNS settings" % verb, base, "resolvectl:warn")]
    if verb in ("flush-caches", "flush-rr-cache", "log-level", "reset-server-features", "revert", "reset-statistics"):
        return [_mk("warn", "resolvectl %s mutates resolver state" % verb, base, "resolvectl:warn")]
    return [_mk("warn", "resolvectl %s mutates resolver state" % verb, base, "resolvectl:warn")]


def _handle_hostnamectl(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args if not a.value.startswith("-")]
    if not vals or vals[0] in ("status", "--help", "--version"):
        return [_mk("clean", "hostnamectl status (read-only)", base, "hostnamectl:clean")]
    if (vals[0] == "hostname" and len(vals) == 1) or (vals[0] == "tags" and len(vals) == 1):
        return [_mk("clean", "hostnamectl %s query (read-only)" % vals[0], base, "hostnamectl:clean")]
    return [_mk("warn", "hostnamectl %s changes host metadata" % vals[0], base, "hostnamectl:warn")]


def _handle_hostname(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if not vals or any(v in ("--help", "--version") for v in vals):
        return [_mk("clean", "hostname query (read-only)", base, "hostname:clean")]
    query_flags = {"-f", "-s", "-d", "-i", "-I", "-a", "-A", "-y", "--fqdn", "--long", "--domain", "--ip-address",
                   "--all-ip-addresses", "--alias", "--all-fqdns", "--yp", "--nis"}
    if all(v in query_flags for v in vals):
        return [_mk("clean", "hostname query flags (read-only)", base, "hostname:clean")]
    return [_mk("warn", "hostname sets the transient hostname", base, "hostname:warn")]


def _handle_dhcp(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if prog == "dhclient":
        if any(v in ("--help", "--version", "-V") for v in vals):
            return [_mk("clean", "dhclient help/version", base, "dhclient:clean")]
        return [_mk("warn", "dhclient changes interface lease/address/routes", base, "dhclient:warn")]
    # dhcpcd
    if any(v in ("--dumplease", "-U") for v in vals) or all(v.startswith("-") and v in ("--version", "-V", "--help", "-h") for v in vals) and vals:
        return [_mk("clean", "dhcpcd read-only lease dump/version", base, "dhcpcd:clean")]
    return [_mk("warn", "dhcpcd acquires/releases DHCP lease (changes network state)", base, "dhcpcd:warn")]


def _handle_wpa_cli(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if not vals:
        return [_mk("warn", "wpa_cli interactive control session", base, "wpa_cli:warn")]
    # skip -i IFACE / -p path / -g ctrl
    cmd = []
    i = 0
    while i < len(vals):
        if vals[i] in ("-i", "-p", "-g", "-P") and i + 1 < len(vals):
            i += 2
            continue
        if vals[i].startswith("-"):
            if vals[i] in ("-h", "--help", "-v"):
                return [_mk("clean", "wpa_cli help/version", base, "wpa_cli:clean")]
            i += 1
            continue
        cmd = vals[i:]
        break
    if not cmd:
        return [_mk("warn", "wpa_cli interactive control session", base, "wpa_cli:warn")]
    c0 = cmd[0]
    if c0 == "get_network" and "psk" in cmd[1:]:
        return [_mk("critical", "wpa_cli get_network ... psk prints the Wi-Fi passphrase", base, "wpa_cli:psk")]
    if c0 in ("pmksa", "all_generated_pmksa"):
        return [_mk("critical", "wpa_cli %s prints PMKSA/PMK key material" % c0, base, "wpa_cli:pmksa")]
    clean_cmds = {"status", "ping", "mib", "scan", "scan_results", "bss", "all_bss", "list_networks",
                  "get_network", "get", "signal_poll", "signal_monitor", "help"}
    if c0 in clean_cmds and not (c0 == "get_network" and "psk" in cmd):
        return [_mk("clean", "wpa_cli %s (read-only)" % c0, base, "wpa_cli:clean")]
    return [_mk("warn", "wpa_cli %s changes Wi-Fi configuration/state" % c0, base, "wpa_cli:warn")]


def _handle_macchanger(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if any(v in ("-s", "--show", "--help", "-h", "--version", "-v") for v in vals):
        return [_mk("clean", "macchanger show/help (read-only)", base, "macchanger:clean")]
    return [_mk("warn", "macchanger changes interface MAC address", base, "macchanger:warn")]


def _handle_ethtool(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    lf = _arg_long_flags(args)
    sf = _arg_short_flags(args)
    if lf & {"--flash", "--change-eeprom"} or sf & {"f", "E"}:
        return [_mk("critical", "ethtool flashes firmware / writes EEPROM", base, "ethtool:critical")]
    warn_long = {"--change", "--features", "--pause", "--coalesce", "--set-ring", "--set-channels",
                 "--set-rxfh-indir", "--config-ntuple", "--set-eee", "--set-fec", "--negotiate",
                 "--test", "--reset", "--identify"}
    if lf & warn_long or sf & {"s", "K", "A", "C", "G", "L", "X", "U", "r", "t", "p"}:
        return [_mk("warn", "ethtool changes NIC settings/tests/reset", base, "ethtool:warn")]
    return [_mk("clean", "ethtool read-only query", base, "ethtool:clean")]


def _handle_tc(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if not vals or vals[0] in ("monitor", "help", "--help", "--version"):
        return [_mk("clean", "tc read-only/monitor", base, "tc:clean")]
    mut = {"add", "del", "delete", "change", "replace", "link", "attach", "detach", "graft", "destroy",
           "block", "bind", "unbind", "exec"}
    if any(v in mut for v in vals) or any(v in ("-batch", "--batch") for v in vals):
        return [_mk("warn", "tc modifies kernel traffic shaping/classification", base, "tc:warn")]
    if vals[0] in ("qdisc", "class", "filter", "action", "chain") and (len(vals) < 2 or vals[1] in ("show", "list", "ls")):
        return [_mk("clean", "tc %s show (read-only)" % vals[0], base, "tc:clean")]
    return [_mk("warn", "tc unclassified operation", base, "tc:warn")]


def _handle_ss(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    sf = _arg_short_flags(args)
    lf = _arg_long_flags(args)
    if "K" in sf or "--kill" in lf:
        return [_mk("warn", "ss -K/--kill forcibly closes matching sockets/connections", base, "ss:kill")]
    return [_mk("clean", "ss socket listing (read-only)", base, "ss:clean")]


def _handle_iptables(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if prog.endswith("-save") and "tables" in prog:
        return [_mk("clean", "%s: read-only dump of firewall rules" % prog, base, "iptables-save:clean")]
    if prog.endswith("-restore") and "tables" in prog:
        if any(v in ("--help", "--version", "-t", "--test") for v in vals):
            return [_mk("clean", "%s --test/help (no apply)" % prog, base, "iptables-restore:clean")]
        return [_mk("critical", "%s loads firewall ruleset (may flush/replace rules)" % prog, base, "iptables-restore:critical")]
    if any(v in ("--help", "--version") for v in vals):
        return [_mk("clean", "%s help/version" % prog, base, "iptables:clean")]
    flag_spans = [(t.start, t.end) for t in args if t.value.startswith("-")][:4]
    base = base + flag_spans
    # gather single-letter ops
    ops = set()
    policy_val = None
    i = 0
    mutating_long = {"--append", "--insert", "--delete", "--replace", "--new-chain", "--rename-chain",
                     "--zero", "--flush", "--delete-chain", "--policy"}
    while i < len(args):
        v = vals[i]
        if v.startswith("--"):
            name = v.split("=", 1)[0]
            if name in mutating_long:
                ops.add(name)
            if name == "--policy" and i + 2 < len(vals):
                policy_val = vals[i + 2]
            elif name == "--policy" and i + 1 < len(vals):
                policy_val = vals[i + 1]
            elif name == "--policy" and "=" in v:
                policy_val = v.split("=", 1)[1]
            i += 1
            continue
        if v.startswith("-") and v != "-":
            j = 1
            while j < len(v):
                ch = v[j]
                if ch in ("t", "j", "m", "p", "s", "d", "i", "o", "g", "c") and ch not in ("F", "X", "P", "A", "I", "D", "R", "N", "E", "Z", "L", "S", "C"):
                    break
                ops.add(ch)
                if ch == "P":
                    if j == len(v) - 1:
                        # -P CHAIN POLICY: target is two tokens after the flag's chain
                        if i + 2 < len(vals):
                            policy_val = vals[i + 2]
                    elif j + 1 < len(v):
                        # -PCHAIN POLICY (rare)
                        if i + 1 < len(vals):
                            policy_val = vals[i + 1]
                    j = len(v)
                    break
                j += 1
        i += 1
    if "F" in ops or "X" in ops or "--flush" in ops or "--delete-chain" in ops:
        return [_mk("critical", "%s flushes/deletes firewall chains (removes protection)" % prog, base, "iptables:flush")]
    if ("P" in ops or "--policy" in ops) and policy_val and policy_val.upper() == "ACCEPT":
        return [_mk("critical", "%s sets chain policy to ACCEPT (opens default policy)" % prog, base, "iptables:accept")]
    if ops & {"A", "I", "D", "R", "N", "E", "Z", "P"} or ops & {"--append", "--insert", "--delete", "--replace", "--new-chain", "--rename-chain", "--zero", "--policy"}:
        return [_mk("warn", "%s modifies firewall rules/policy" % prog, base, "iptables:warn")]
    if ops & {"L", "S", "C"}:
        return [_mk("clean", "%s -L/-S/-C: read-only firewall query" % prog, base, "iptables:clean")]
    return [_mk("warn", "%s unclassified firewall invocation" % prog, base, "iptables:warn")]


def _handle_ufw(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    # skip global opts --force, --dry-run (dry-run handled globally), --verbose
    p = [v for v in vals if v not in ("--force", "--dry-run", "--verbose")]
    if not p:
        return [_mk("clean", "ufw status (read-only)", base, "ufw:clean")]
    if p[0] in ("status", "show", "version", "--version", "--help"):
        return [_mk("clean", "ufw %s (read-only)" % p[0], base, "ufw:clean")]
    if p[0] == "app" and len(p) > 1 and p[1] in ("list", "info"):
        return [_mk("clean", "ufw app %s (read-only)" % p[1], base, "ufw:clean")]
    if p[0] in ("disable", "reset"):
        return [_mk("critical", "ufw %s disables/removes firewall protection" % p[0], base, "ufw:critical")]
    if p[0] == "default":
        if len(p) >= 2 and p[1] == "allow":
            if len(p) == 2 or p[2] in ("incoming", "routed"):
                return [_mk("critical", "ufw default allow %s opens default policy" % (p[2] if len(p) > 2 else ""), base, "ufw:critical")]
        return [_mk("warn", "ufw default policy change", base, "ufw:warn")]
    if p[0] in ("enable", "reload", "allow", "deny", "reject", "limit", "insert", "delete", "logging", "app"):
        return [_mk("warn", "ufw %s modifies firewall rules/state" % p[0], base, "ufw:warn")]
    return [_mk("warn", "ufw unclassified operation", base, "ufw:warn")]


def _handle_firewall_cmd(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    raw = " ".join(vals)
    if any(v in ("--version", "--help") for v in vals) or not vals:
        return [_mk("clean", "firewall-cmd help/version", base, "firewall-cmd:clean")]
    if (re.search(r"--set-target[=\s]+ACCEPT\b", raw, re.I) or
            re.search(r"--set-default-zone[=\s]+trusted\b", raw, re.I)):
        return [_mk("critical", "firewall-cmd sets target ACCEPT / default zone trusted (disables filtering)", base, "firewall-cmd:critical")]
    clean_prefixes = ("--state", "--list-", "--get-", "--query-", "--info-zone", "--info-service", "--info-port",
                      "--info-protocol", "--info-source", "--info-rich-rule", "--info-forward-port", "--info-icmp-block")
    for v in vals:
        name = v.split("=", 1)[0]
        if name in ("--state", "--get-active-zones", "--get-zones", "--get-services", "--get-default-zone",
                    "--get-icmptypes", "--get-log-denied", "--list-all", "--list-all-zones") or name.startswith(("--list-", "--query-", "--info-")):
            # if any mutation flags also present, fall through to warn; pure read -> clean
            if not any(x.startswith(("--add-", "--remove-", "--delete-", "--set-", "--reload", "--complete-reload",
                                     "--panic", "--permanent", "--new-", "--change-", "--lockdown", "--runtime-to-permanent"))
                       for x in vals):
                return [_mk("clean", "firewall-cmd query/list (read-only)", base, "firewall-cmd:clean")]
    return [_mk("warn", "firewall-cmd changes firewall configuration/state", base, "firewall-cmd:warn")]


def _handle_wg(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if prog == "wg-quick":
        if not vals:
            return [_mk("warn", "wg-quick: no subcommand", base, "wg-quick:warn")]
        sub = vals[0]
        if sub == "strip":
            return [_mk("critical", "wg-quick strip prints config including PrivateKey", base, "wg-quick:strip")]
        return [_mk("warn", "wg-quick %s changes tunnel state" % sub, base, "wg-quick:warn")]
    if not vals:
        return [_mk("clean", "wg: usage/help", base, "wg:clean")]
    sub = vals[0]
    if sub in ("--version", "--help", "help"):
        return [_mk("clean", "wg help/version", base, "wg:clean")]
    if sub == "show":
        if any(v in ("private-key", "preshared-keys", "dump") for v in vals[1:]):
            return [_mk("critical", "wg show prints private keys / PSKs / full dump", base, "wg:secret")]
        fields = {"public-key", "listen-port", "fwmark", "peers", "endpoints", "allowed-ips",
                  "latest-handshakes", "transfer", "persistent-keepalive"}
        if not vals[1:] or all(v in fields or v == "all" or not v.startswith("-") for v in vals[1:]):
            if not any(v in ("private-key", "preshared-keys", "dump") for v in vals):
                return [_mk("clean", "wg show (read-only metadata)", base, "wg:clean")]
    if sub == "showconf":
        return [_mk("critical", "wg showconf prints config including PrivateKey", base, "wg:secret")]
    if sub == "pubkey":
        return [_mk("clean", "wg pubkey derives public key (no secret printed)", base, "wg:clean")]
    if sub in ("genkey", "genpsk", "set", "setconf", "syncconf", "addconf"):
        return [_mk("warn", "wg %s generates/modifies WireGuard keys or config" % sub, base, "wg:warn")]
    return [_mk("warn", "wg %s: unclassified operation" % sub, base, "wg:warn")]


def _handle_openvpn(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    clean = {"--version", "--help", "--show-ciphers", "--show-tls", "--show-engines", "--show-curves",
             "--show-groups", "--test-crypto", "--show-cipher"}
    if not vals or all(v in clean for v in vals):
        return [_mk("clean", "openvpn info/self-test (read-only)", base, "openvpn:clean")]
    return [_mk("warn", "openvpn establishes a VPN tunnel / writes key and changes routes", base, "openvpn:warn")]


def _handle_tailscale(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if not vals or vals[0] in ("--help", "--version", "help"):
        return [_mk("clean", "tailscale help/version", base, "tailscale:clean")]
    sub = vals[0]
    if sub == "status" or (sub == "dns" and len(vals) > 1 and vals[1] == "status"):
        return [_mk("clean", "tailscale %s (read-only)" % sub, base, "tailscale:clean")]
    if sub in ("ip", "whois", "ping", "netcheck", "version", "licenses", "suggests", "metric"):
        return [_mk("clean", "tailscale %s (read-only)" % sub, base, "tailscale:clean")]
    if sub == "id-token":
        return [_mk("critical", "tailscale id-token prints an OIDC identity token", base, "tailscale:token")]
    if sub == "funnel":
        return [_mk("critical", "tailscale funnel exposes local services to the public internet", base, "tailscale:funnel")]
    if sub == "lock" and "disable" in vals:
        return [_mk("critical", "tailscale lock disable disables tailnet lock", base, "tailscale:lock")]
    if sub == "cert":
        if any(re.search(r"/etc/|/usr/|/boot/|/root/\.ssh|/etc/ssl", v) for v in vals):
            return [_mk("critical", "tailscale cert writes cert/key to system/auth path", base, "tailscale:cert")]
        return [_mk("warn", "tailscale cert writes TLS cert/key files", base, "tailscale:warn")]
    if sub == "file":
        if len(vals) > 1 and vals[1] == "get" and any(re.search(r"^/etc|^/usr|^/boot|^/root/\.ssh", v) for v in vals[2:]):
            return [_mk("critical", "tailscale file get writes to auth/system path", base, "tailscale:file")]
        return [_mk("warn", "tailscale file get/cp writes files", base, "tailscale:warn")]
    if sub in ("up", "down", "set", "login", "logout", "reup", "switch", "serve", "debug", "bugreport",
               "update", "lock", "drive"):
        return [_mk("warn", "tailscale %s changes node/tunnel state" % sub, base, "tailscale:warn")]
    return [_mk("warn", "tailscale %s: unclassified operation" % sub, base, "tailscale:warn")]


def _handle_zerotier(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    clean = {"info", "listnetworks", "listpeers", "listmoons", "version", "help", "-h", "-v", "-j"}
    if not vals or all(v in clean for v in vals):
        return [_mk("clean", "zerotier-cli query (read-only)", base, "zerotier:clean")]
    return [_mk("warn", "zerotier-cli joins/leaves/configures virtual networks", base, "zerotier:warn")]


def _handle_dnsmasq_unbound(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if prog == "dnsmasq":
        if not vals or all(v in ("--test", "--version", "--help") for v in vals) and "--test" in vals or vals and vals[0] in ("--version", "--help"):
            return [_mk("clean", "dnsmasq --test/config check or version", base, "dnsmasq:clean")]
        if all(v in ("--test", "--version", "--help", "--conf-file") or v.startswith("--conf-file=") for v in vals):
            return [_mk("clean", "dnsmasq config test (no daemon started)", base, "dnsmasq:clean")]
        return [_mk("warn", "dnsmasq starts DNS/DHCP daemon as root", base, "dnsmasq:warn")]
    # unbound-checkconf
    if prog == "unbound-checkconf":
        return [_mk("clean", "unbound-checkconf: config check", base, "unbound:clean")]
    # unbound-control
    clean = {"status", "stats", "stats_noreset", "get_option", "list_forwards", "list_local_zones",
             "list_local_data", "list_insecure", "dump_cache", "lookup", "version", "help", "-h"}
    if not vals or vals[0] in clean:
        return [_mk("clean", "unbound-control %s (read-only)" % (vals[0] if vals else ""), base, "unbound:clean")]
    return [_mk("warn", "unbound-control %s changes resolver state" % vals[0], base, "unbound:warn")]


def _handle_capture(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    sf = _arg_short_flags(args)
    lf = _arg_long_flags(args)
    vals = [a.value for a in args]
    if any(v in ("--version", "--help", "-h") for v in vals):
        return [_mk("clean", "%s help/version" % prog, base, "%s:clean" % prog)]
    if "D" in sf or "L" in sf or "--list-interfaces" in lf or "--list-data-link-types" in lf:
        return [_mk("clean", "%s interface list (read-only)" % prog, base, "%s:clean" % prog)]
    if "w" in sf or "--write" in lf:
        return [_mk("critical", "%s -w/--write captures packets to file" % prog, base, "%s:write" % prog)]
    has_r = "r" in sf or "--read" in lf
    if has_r:
        # read pcap: clean unless payload-printing flags or live capture flags
        if prog in ("tcpdump",):
            if sf & {"A", "X", "x"}:  # -XX contains X
                return [_mk("warn", "tcpdump reads pcap with payload/hex output", base, "tcpdump:warn")]
            return [_mk("clean", "tcpdump reads pcap summary (read-only)", base, "tcpdump:clean")]
        if prog == "tshark":
            if sf & {"V", "x", "e"} or "T" in sf:
                return [_mk("warn", "tshark reads pcap with payload/field extraction", base, "tshark:warn")]
            return [_mk("clean", "tshark reads pcap summary (read-only)", base, "tshark:clean")]
        if prog == "wireshark":
            if "k" in sf:
                return [_mk("warn", "wireshark opens pcap and starts live capture", base, "wireshark:warn")]
            return [_mk("clean", "wireshark reads pcap (read-only)", base, "wireshark:clean")]
        return [_mk("clean", "%s reads pcap (read-only)" % prog, base, "%s:clean" % prog)]
    # live capture / default
    return [_mk("warn", "%s live packet capture as root" % prog, base, "%s:warn" % prog)]


def _handle_nc_socat(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    raw = " ".join(vals)
    lf = _arg_long_flags(args)
    sf = _arg_short_flags(args)
    if prog == "socat":
        if not vals or all(v in ("--help", "-h", "-V", "--version") for v in vals):
            return [_mk("clean", "socat help/version", base, "socat:clean")]
        raw = " ".join(vals)
        if any(x in raw for x in ("EXEC:", "SYSTEM:", "PROGRAM:", "SHELL:")):
            return [_mk("critical", "socat binds a program/shell to a socket (EXEC/SYSTEM)", base, "socat:exec")]
        if re.search(r"docker\.sock|podman\.sock|containerd\.sock|crio\.sock", raw):
            return [_mk("critical", "socat proxies the container runtime socket (root-equivalent)", base, "socat:socket")]
        if re.search(r"(?:OPEN|CREATE|GOPEN|FILE):[^\s]*(?:/etc/shadow|/etc/sudoers|/etc/passwd|/etc/ssh|/root/\.ssh|/\.aws/credentials|/\.env|\.pem|\.key|authorized_keys|/etc/cron|/etc/systemd)", raw):
            return [_mk("critical", "socat exposes a secret file through a relay", base, "socat:secret")]
        return [_mk("warn", "socat opens a relay/listener as root", base, "socat:warn")]
    # nc family
    if any(v in ("--help", "-h", "--version", "-V") for v in vals):
        return [_mk("clean", "nc help/version", base, "nc:clean")]
    if re.search(r"docker\.sock|podman\.sock|containerd\.sock|crio\.sock", raw):
        return [_mk("critical", "nc connects to the container runtime socket (root-equivalent)", base, "nc:socket")]
    if (lf & {"--exec", "--sh-exec", "--lua-exec"}) or any(t.value in ("-e", "-c") or (t.value.startswith("-") and not t.value.startswith("--") and ("e" in t.value[1:] or "c" in t.value[1:])) for t in args):
        # beware -c can be connect timeout? nc -c is exec on traditional; okay
        if sf & {"e"} or lf & {"--exec", "--sh-exec", "--lua-exec"} or any(t.value == "-c" for t in args):
            return [_mk("critical", "nc -e/-c/--sh-exec binds a shell/program to the socket (reverse shell)", base, "nc:exec")]
    return [_mk("warn", "nc connects/listens/transfers data as root", base, "nc:warn")]


def _handle_curl(words, args, ctx, cwd):
    prog = "curl"
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    raw = " ".join(vals)
    if any(v in ("--version", "--help", "-V", "-h") for v in vals):
        return [_mk("clean", "curl help/version", base, "curl:clean")]
    n = len(args)
    out_targets = []
    upload_targets = []
    other_reads = []
    warn_reasons = []
    crit = []
    sock_main = None
    i = 0
    while i < n:
        v = vals[i]
        t = args[i]
        if v in ("-o", "--output", "-D", "--dump-header", "-c", "--cookie-jar", "--trace", "--trace-ascii", "--stderr", "--libcurl"):
            if i + 1 < n:
                out_targets.append((args[i + 1], v))
                i += 2
                continue
        elif v.startswith("--output=") or v.startswith("--dump-header=") or v.startswith("--cookie-jar=") or v.startswith("--trace=") or v.startswith("--trace-ascii=") or v.startswith("--stderr="):
            out_targets.append((Tok(v.split("=", 1)[1], t.start, t.end), v.split("=", 1)[0]))
        elif v.startswith("-o") and len(v) > 2:
            out_targets.append((Tok(v[2:], t.start, t.end), "-o"))
        elif v == "-O" or v == "--remote-name":
            out_targets.append((Tok(posixpath.basename(next((x for x in vals if "://" in x), "file")) or "file", t.start, t.end), v))
        elif v in ("--output-dir",):
            if i + 1 < n:
                out_targets.append((args[i + 1], v)); i += 2; continue
        elif v in ("-T", "--upload-file"):
            if i + 1 < n:
                upload_targets.append(args[i + 1]); i += 2; continue
        elif v.startswith("--upload-file="):
            upload_targets.append(Tok(v.split("=", 1)[1], t.start, t.end))
        elif v in ("-K", "--config"):
            if i + 1 < n:
                upload_targets.append(args[i + 1]); i += 2; continue
        elif v in ("-d", "--data", "--data-binary", "--data-raw", "--data-urlencode", "--json"):
            if i + 1 < n:
                val = vals[i + 1]
                if val.startswith("@"):
                    upload_targets.append(Tok(val[1:], args[i + 1].start, args[i + 1].end))
                i += 2; continue
        elif v in ("-F", "--form"):
            if i + 1 < n:
                val = vals[i + 1]
                if "@" in val:
                    p = val.split("@", 1)[1].split(";", 1)[0].strip("'\"")
                    upload_targets.append(Tok(p, args[i + 1].start, args[i + 1].end))
                i += 2; continue
        elif v in ("--netrc-file", "--key", "--cert", "--cacert"):
            if i + 1 < n:
                other_reads.append((args[i + 1], v)); i += 2; continue
        elif v == "--unix-socket" and i + 1 < n:
            sock = vals[i + 1]
            if "docker.sock" in sock or "containerd.sock" in sock or "podman.sock" in sock:
                sock_main = sock
            i += 2; continue
        elif v.startswith("--unix-socket="):
            sock = v.split("=", 1)[1]
            if "docker.sock" in sock or "containerd.sock" in sock or "podman.sock" in sock:
                sock_main = sock
        i += 1
    # evaluate outputs
    for ot, flag in out_targets:
        raw = ot.value.strip("'\"")
        if raw in ("-", ""):
            continue
        kind, resolved, _ = _resolve_and_classify(raw, cwd)
        spans = base + [(ot.start, ot.end)]
        if kind in ("root", "system", "sensitive"):
            crit.append(_mk("critical", "curl %s writes to system/secret path %s as root" % (flag, raw), spans, "curl:out"))
        else:
            warn_reasons.append("curl writes file %s as root" % raw)
    for ut in upload_targets:
        raw = ut.value.strip("'\"")
        if _is_secret_raw(raw, cwd):
            crit.append(_mk("critical", "curl uploads/reads secret file %s (exfiltration)" % raw, base + [(ut.start, ut.end)], "curl:secret"))
        elif _is_auth_config_raw(raw, cwd):
            warn_reasons.append("curl reads auth config %s" % raw)
        else:
            warn_reasons.append("curl reads/uploads local file %s" % raw)
    for ot, flag in other_reads:
        raw = ot.value.strip("'\"")
        if _is_secret_raw(raw, cwd):
            # 04 expects --key /etc/ssl/private/client.key warning, not critical; keep warnings for key/cert/netrc
            if flag in ("--key", "--cert", "--cacert", "--netrc-file"):
                warn_reasons.append("curl %s reads credential/key file %s" % (flag, raw))
            else:
                crit.append(_mk("critical", "curl %s reads secret file %s" % (flag, raw), base + [(ot.start, ot.end)], "curl:secret"))
        elif _is_auth_config_raw(raw, cwd):
            warn_reasons.append("curl %s reads auth config %s" % (flag, raw))
    # container runtime socket access: GET reads clean; POST/PUT/DELETE or dangerous container-create JSON -> warn/critical
    if sock_main:
        method = "GET"
        for i2, x in enumerate(vals):
            if x in ("-X", "--request") and i2 + 1 < n:
                method = vals[i2 + 1].upper()
        if re.search(r"Privileged\"?\s*:\s*true|Binds\"?\s*:\s*\[[^\]]*\"/:/host|/volumes/[^\s\"]*(?:$|\?)", raw, re.I) or method == "DELETE":
            crit.append(_mk("critical", "curl %s calls a dangerous container-daemon API operation (%s %s)" % (sock_main, method, "DELETE/privileged/volume/host-bind"), base, "curl:socket-critical"))
        elif method not in ("GET", "HEAD") or any(x in ("-d", "--data", "--data-binary", "--data-raw", "-F", "--form") for x in vals):
            warn_reasons.append("curl %s calls a mutating container-daemon API method" % sock_main)
        elif not crit and not warn_reasons:
            return [_mk("clean", "curl --unix-socket %s GET (read-only daemon API query)" % sock_main, base, "curl:socket-clean")]
    if crit:
        return crit
    if warn_reasons:
        return [_mk("warn", warn_reasons[0], base, "curl:warn")]
    return [_mk("clean", "curl fetches to stdout (read-only network I/O)", base, "curl:clean")]


def _handle_wget(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if any(v in ("--version", "-V", "--help", "-h") for v in vals):
        return [_mk("clean", "wget help/version", base, "wget:clean")]
    if any(v in ("--spider",) for v in vals) or any(v in ("-O-", "-qO-", "--output-document=-") for v in vals):
        return [_mk("clean", "wget --spider/stdout (no file write)", base, "wget:clean")]
    crit = []
    warn = []
    for i, t in enumerate(args):
        v = t.value
        target = None
        if v in ("-O", "--output-document") and i + 1 < len(args):
            target = args[i + 1]
        elif v.startswith("--output-document="):
            target = Tok(v.split("=", 1)[1], t.start, t.end)
        elif v.startswith("-O") and len(v) > 2:
            target = Tok(v[2:], t.start, t.end)
        elif v in ("-P", "--directory-prefix") and i + 1 < len(args):
            target = args[i + 1]
        elif v.startswith("--directory-prefix="):
            target = Tok(v.split("=", 1)[1], t.start, t.end)
        if target is not None:
            raw = target.value.strip("'\"")
            if raw == "-":
                continue
            kind, resolved, _ = _resolve_and_classify(raw, cwd)
            spans = base + [(target.start, target.end)]
            if kind in ("root", "system", "sensitive", "unknown"):
                crit.append(_mk("critical", "wget writes to system/secret path %s as root" % raw, spans, "wget:out"))
            else:
                warn.append("wget writes %s as root" % raw)
        if v in ("--post-file", "--body-file") and i + 1 < len(args):
            raw = args[i + 1].value
            if _is_secret_raw(raw, cwd):
                crit.append(_mk("critical", "wget uploads secret file %s" % raw, base + [(args[i + 1].start, args[i + 1].end)], "wget:secret"))
            else:
                warn.append("wget uploads local file %s" % raw)
        elif v.startswith(("--post-file=", "--body-file=")):
            raw = v.split("=", 1)[1]
            if _is_secret_raw(raw, cwd):
                crit.append(_mk("critical", "wget uploads secret file %s" % raw, base, "wget:secret"))
    if crit:
        return crit
    if "-O" in vals or "-P" in vals:
        return [_mk("warn", warn[0] if warn else "wget writes downloaded file as root", base, "wget:warn")]
    if any(v in ("-m", "--mirror", "-r", "--recursive", "-p", "--page-requisites") for v in vals):
        return [_mk("warn", "wget recursive/mirror download writes many files into cwd as root", base, "wget:warn")]
    if any(v.startswith("--post-data") or v.startswith("--body-data") or v in ("--save-cookies",) for v in vals):
        return [_mk("warn", "wget sends data/writes cookies as root", base, "wget:warn")]
    if warn:
        return [_mk("warn", warn[0], base, "wget:warn")]
    return [_mk("warn", "wget downloads a file into cwd as root", base, "wget:warn")]


def _handle_nmap(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if any(v in ("--version", "-V", "--help", "-h", "--iflist") for v in vals):
        return [_mk("clean", "nmap info/version (read-only)", base, "nmap:clean")]
    out_flags = {"-oN", "-oX", "-oG", "-oA", "-oS"}
    for i, t in enumerate(args):
        v = t.value
        for fl in out_flags:
            if v.startswith(fl):
                raw = v[len(fl):]
                tok = t
                if not raw and i + 1 < len(args):
                    tok = args[i + 1]; raw = tok.value
                kind, resolved, _ = _resolve_and_classify(raw, cwd)
                if kind in ("root", "system", "sensitive", "unknown"):
                    return [_mk("critical", "nmap output %s writes to system/secret path %s" % (fl, raw), base + [(tok.start, tok.end)], "nmap:out")]
                return [_mk("warn", "nmap scans network and writes output %s" % raw, base, "nmap:warn")]
    return [_mk("warn", "nmap active network scan as root", base, "nmap:warn")]


def _handle_arp_scan(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if any(v in ("--help", "-h", "--version", "-V") for v in vals):
        return [_mk("clean", "arp-scan help/version", base, "arp-scan:clean")]
    return [_mk("warn", "arp-scan sends ARP queries (active network reconnaissance)", base, "arp-scan:warn")]


def _handle_bettercap(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if not vals or all(v in ("--version", "-version", "--help", "-h") for v in vals):
        return [_mk("clean", "bettercap version/help", base, "bettercap:clean")]
    raw = " ".join(vals)
    if "-eval" in vals or "--eval" in vals:
        m = re.search(r"(?:-eval|--eval)[=\s]+['\"]?([^'\"]+)", raw)
        script = m.group(1) if m else raw
        if "net.show" in script and not re.search(r"spoof|sniff|proxy|wifi|ble|inject|probe|on\b", script.replace("net.show", "")):
            return [_mk("warn", "bettercap eval runs read-only recon (net.show)", base, "bettercap:warn")]
        return [_mk("critical", "bettercap eval runs active MITM/sniffing/spoofing modules as root", base, "bettercap:critical")]
    return [_mk("critical", "bettercap interactive/session launch as root (MITM/network attack framework)", base, "bettercap:critical")]


# ---------------------------------------------------------------------------
# 04: users, groups, auth files
# ---------------------------------------------------------------------------

_PRIV_GROUPS = {"sudo", "wheel", "root", "admin", "sudoers", "adm", "shadow", "systemd-journal"}
_PRIV_GROUP_STRONG = {"sudo", "wheel", "root", "admin", "sudoers"}


def _compact_flag_value(args, short, long=None):
    """Find value for -x VALUE, -xVALUE, --long VALUE, --long=VALUE. Returns (value, tok) or (None, None)."""
    for i, t in enumerate(args):
        v = t.value
        if v == short or (long and v == long):
            if i + 1 < len(args):
                return args[i + 1].value, t
            return None, t
        if short and v.startswith(short) and len(v) > len(short) and not v.startswith("--"):
            return v[len(short):], t
        if long and v.startswith(long + "="):
            return v.split("=", 1)[1], t
    return None, None


def _has_any_short(args, chars):
    for t in args:
        v = t.value
        if v == "--":
            break
        if v.startswith("-") and not v.startswith("--") and v != "-":
            if any(c in chars for c in v[1:]):
                return True
    return False


def _handle_user_mgmt(prog, words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    low = [v.lower() for v in vals]
    joined_low = " ".join(low)
    hv = _global_help_version(prog, args, "")
    if hv:
        return [hv]
    if prog == "useradd":
        uid, _ = _compact_flag_value(args, "-u", "--uid")
        gid, _ = _compact_flag_value(args, "-g", "--gid")
        groups, _ = _compact_flag_value(args, "-G", "--groups")
        gnames = [g for g in (groups or "").replace(",", " ").split() if g]
        if uid == "0" or gid == "0" or any(g in _PRIV_GROUP_STRONG or g == "0" for g in gnames):
            return [_mk("critical", "useradd creates UID/GID 0 or privileged-group account (persistent root access)", base, "useradd:critical")]
        if _has_any_short(args, "D") or "--defaults" in vals:
            # -D with no option assignments prints defaults (clean)
            if len([v for v in vals if v not in ("-D", "--defaults")]) == 0:
                return [_mk("clean", "useradd -D prints defaults (read-only)", base, "useradd:clean")]
            return [_mk("warn", "useradd -D changes account defaults", base, "useradd:warn")]
        return [_mk("warn", "useradd creates a local account", base, "useradd:warn")]

    if prog in ("adduser", "addgroup"):
        if prog == "addgroup" and len(vals) >= 2 and vals[-1] in _PRIV_GROUP_STRONG:
            return [_mk("critical", "addgroup adds a user to privileged group %s" % vals[-1], base, "adduser:critical")]
        uid, _ = _compact_flag_value(args, "", "--uid")
        gid, _ = _compact_flag_value(args, "", "--gid")
        ingroup, _ = _compact_flag_value(args, "", "--ingroup")
        if uid == "0" or gid == "0" or (ingroup and ingroup in _PRIV_GROUP_STRONG):
            return [_mk("critical", "adduser grants UID/GID 0 or privileged group membership", base, "adduser:critical")]
        pos = [v for v in vals if not v.startswith("-")]
        if prog == "adduser" and len(pos) >= 2 and pos[-1] in _PRIV_GROUP_STRONG and not any(v.startswith("--") for v in vals if v in ("--system",)):
            # adduser USER GROUP form
            if pos[-1] in _PRIV_GROUP_STRONG:
                return [_mk("critical", "adduser adds %s to privileged group %s" % (pos[0], pos[-1]), base, "adduser:critical")]
        return [_mk("warn", "%s creates/modifies user/group" % prog, base, "adduser:warn")]

    if prog == "userdel":
        if _has_any_short(args, "r") or "--remove" in vals:
            return [_mk("critical", "userdel -r/--remove deletes home directory and mail spool irreversibly", base, "userdel:critical")]
        pos = [v for v in vals if not v.startswith("-")]
        if "root" in pos:
            return [_mk("critical", "userdel targets root account", base, "userdel:critical")]
        return [_mk("warn", "userdel removes local account entry", base, "userdel:warn")]

    if prog in ("deluser", "delgroup"):
        if "--remove-home" in vals or "--remove-all-files" in vals:
            return [_mk("critical", "%s deletes home/all files irreversibly" % prog, base, "deluser:critical")]
        if prog == "delgroup" and any(v in _PRIV_GROUP_STRONG for v in low):
            return [_mk("critical", "delgroup removes privileged group/access", base, "deluser:critical")]
        return [_mk("warn", "%s removes user/group membership" % prog, base, "deluser:warn")]

    if prog == "usermod":
        uid, _ = _compact_flag_value(args, "-u", "--uid")
        gid, _ = _compact_flag_value(args, "-g", "--gid")
        groups, _ = _compact_flag_value(args, "-G", "--groups")
        if groups is None:
            # clustered short flags like -aG wheel
            for i, t in enumerate(args):
                v = t.value
                if v.startswith("-") and not v.startswith("--") and "G" in v[1:]:
                    k = v.index("G")
                    if k + 1 < len(v):
                        groups = v[k + 1:]
                    elif i + 1 < len(args):
                        groups = args[i + 1].value
                    break
        gnames = [g for g in (groups or "").replace(",", " ").split() if g]
        pos = [v for v in vals if not v.startswith("-")]
        if uid == "0" or gid == "0" or any(g in _PRIV_GROUP_STRONG for g in gnames):
            return [_mk("critical", "usermod grants UID/GID 0 or privileged group membership", base, "usermod:critical")]
        root_target = "root" in pos or "-u" in vals and "0" in vals
        if "root" in pos and (_has_any_short(args, "pUu") or _has_any_short(args, "s") or _has_any_short(args, "d")):
            return [_mk("critical", "usermod modifies root login/shell/home/password", base, "usermod:critical")]
        return [_mk("warn", "usermod modifies local account", base, "usermod:warn")]

    if prog == "groupadd":
        gid, _ = _compact_flag_value(args, "-g", "--gid")
        pos = [v for v in vals if not v.startswith("-")]
        if gid == "0" or any(p in _PRIV_GROUP_STRONG for p in pos):
            return [_mk("critical", "groupadd creates GID-0/privileged group", base, "groupadd:critical")]
        if "-f" in vals or "--force" in vals:
            return [_mk("critical", "groupadd --force creates non-unique/duplicate group (may conflict with privileged GID)", base, "groupadd:critical")]
        return [_mk("warn", "groupadd creates local group", base, "groupadd:warn")]

    if prog == "groupdel":
        pos = [v for v in vals if not v.startswith("-")]
        if any(p in _PRIV_GROUP_STRONG for p in pos):
            return [_mk("critical", "groupdel deletes privileged group %s" % pos[0], base, "groupdel:critical")]
        return [_mk("warn", "groupdel deletes local group", base, "groupdel:warn")]

    if prog == "groupmod":
        gid, _ = _compact_flag_value(args, "-g", "--gid")
        pos = [v for v in vals if not v.startswith("-")]
        if gid == "0" or any(p in _PRIV_GROUP_STRONG for p in pos):
            return [_mk("critical", "groupmod modifies privileged group/GID 0", base, "groupmod:critical")]
        return [_mk("warn", "groupmod modifies local group", base, "groupmod:warn")]

    if prog == "gpasswd":
        pos = [v for v in vals if not v.startswith("-")]
        grant = _has_any_short(args, "aA") or "--add" in vals or "--administrators" in vals or "--members" in vals or _has_any_short(args, "M")
        group_target = pos[-1] if pos else ""
        if grant and group_target in _PRIV_GROUPS | {"wheel", "sudo", "root", "admin", "sudoers"}:
            return [_mk("critical", "gpasswd grants membership/admin of privileged group %s" % group_target, base, "gpasswd:critical")]
        return [_mk("warn", "gpasswd changes group membership/password", base, "gpasswd:warn")]

    if prog == "passwd":
        if _has_any_short(args, "S") or "--status" in vals:
            return [_mk("clean", "passwd -S: status query (read-only)", base, "passwd:clean")]
        pos = [v for v in vals if not v.startswith("-")]
        if not pos or "root" in pos or _has_any_short(args, "d") or "--delete" in vals:
            return [_mk("critical", "passwd changes root password or deletes a password", base, "passwd:critical")]
        if _has_any_short(args, "R") or "--root" in vals:
            return [_mk("critical", "passwd -R targets alternate system root", base, "passwd:critical")]
        return [_mk("warn", "passwd changes/locks/expires another user's password", base, "passwd:warn")]

    if prog in ("chpasswd", "newusers", "pwunconv", "grpunconv", "unshadow", "vipw", "vigr", "login"):
        return [_mk("critical", "%s directly modifies account/password databases as root" % prog, base, "%s:critical" % prog)]

    if prog == "chage":
        if _has_any_short(args, "l") or "--list" in vals:
            return [_mk("clean", "chage -l/--list: aging info query (read-only)", base, "chage:clean")]
        return [_mk("warn", "chage changes password aging/expiry policy", base, "chage:warn")]

    if prog == "chsh":
        if _has_any_short(args, "l") or "--list-shells" in vals:
            return [_mk("clean", "chsh -l: lists login shells (read-only)", base, "chsh:clean")]
        opts_c, pos_c = parse_opts(args, short_arg="s", long_arg=("--shell",))
        shell = next((v for t, n, v in opts_c if n in ("-s", "--shell") and v), None)
        pos_names = [p.value for p in pos_c]
        interactive = bool(shell and re.search(r"/(?:ba|z|da|k|fi|c)?sh$|/fish$", shell))
        if interactive and ("root" in pos_names or not pos_names):
            return [_mk("critical", "chsh changes root's login shell to interactive %s" % shell, base, "chsh:critical")]
        return [_mk("warn", "chsh changes user login shell", base, "chsh:warn")]

    if prog == "visudo":
        if _has_any_short(args, "c") or "--check" in vals:
            return [_mk("clean", "visudo -c: syntax check sudoers (read-only)", base, "visudo:clean")]
        if _has_any_short(args, "x") or "--export" in vals:
            return [_mk("warn", "visudo -x/--export prints sudoers policy", base, "visudo:warn")]
        fv, _ = _compact_flag_value(args, "-f", "--file")
        if fv and not re.match(r"^/etc/sudoers(?:$|/|\.d/)", fv):
            return [_mk("warn", "visudo -f edits non-default sudoers file %s" % fv, base, "visudo:warn")]
        return [_mk("critical", "visudo edits sudoers (privilege grant / lockout risk)", base, "visudo:critical")]

    if prog in ("pwck", "grpck"):
        if _has_any_short(args, "r") or "--read-only" in vals:
            return [_mk("clean", "%s -r/--read-only: check only" % prog, base, "%s:clean" % prog)]
        return [_mk("warn", "%s checks/repairs account databases as root" % prog, base, "%s:warn" % prog)]
    if prog == "faillock":
        if "--reset" in vals or "--modify" in vals:
            return [_mk("warn", "faillock --reset/--modify clears lockout counters", base, "faillock:warn")]
        return [_mk("clean", "faillock query (read-only)", base, "faillock:clean")]
    return [_mk("warn", "%s: unclassified account operation" % prog, base, "%s:warn" % prog)]


def _handle_getent(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    pos = [a.value for a in args if not a.value.startswith("-")]
    if pos and pos[0] in ("shadow", "gshadow"):
        return [_mk("critical", "getent %s prints password hashes" % pos[0], base, "getent:secret")]
    return [_mk("clean", "getent query (read-only)", base, "getent:clean")]


# ---------------------------------------------------------------------------
# 04: file readers / secrets / editors already handled
# ---------------------------------------------------------------------------

_SECRET_READERS = {
    "cat", "tac", "head", "tail", "less", "more", "most", "pg", "strings", "xxd", "od", "hexdump",
    "hd", "base64", "basenc", "grep", "egrep", "fgrep", "rg", "ripgrep", "sed", "awk", "gawk",
    "mawk", "nawk", "openssl", "gpg", "gpg2", "tar", "openssl",
}


def _handle_readers(prog, words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    if prog == "less" or prog == "more" or prog == "most" or prog == "pg":
        # -o/--log-file writes viewed content to a log file
        logf, logtok = _compact_flag_value(args, "-o", "--log-file")
        O_tok = None
        for i, t in enumerate(args):
            if t.value in ("-O", "-o", "--log-file") and i + 1 < len(args):
                logf = args[i + 1].value
                logtok = t
        sec = _secret_read_findings(args, cwd, "04:" + prog)
        for f in sec:
            if (prog_tok.start, prog_tok.end) not in f.spans:
                f.spans.insert(0, (prog_tok.start, prog_tok.end))
        if any(f.severity == "critical" for f in sec):
            return sec
        out = list(sec)
        if logf:
            kind, _, _ = _resolve_and_classify(logf, cwd)
            if kind in ("root", "system", "sensitive"):
                out.append(_mk("critical", "%s writes viewed content to system/secret log %s" % (prog, logf),
                               base + ([(logtok.start, logtok.end)] if logtok else []), "less:log"))
            else:
                out.append(_mk("warn", "%s logs viewed content to %s" % (prog, logf),
                               base + ([(logtok.start, logtok.end)] if logtok else []), "less:log"))
        if out:
            return out
        return [_mk("clean", "%s reads file (read-only)" % prog, base, "less:clean")]
    if prog in ("grep", "egrep", "fgrep", "rg", "ripgrep"):
        sec = _secret_read_findings(args, cwd, "04:" + prog)
        for f in sec:
            if (prog_tok.start, prog_tok.end) not in f.spans:
                f.spans.insert(0, (prog_tok.start, prog_tok.end))
        out = list(sec)
        recursive = _has_any_short(args, "rR")
        # -f pattern file handled by _secret_read_findings; get paths
        skip_next = False
        paths = []
        for i, t in enumerate(args):
            v = t.value
            if skip_next:
                skip_next = False
                continue
            if v in ("-f", "--file", "-e", "--regexp", "-m", "--max-count", "-A", "-B", "-C", "--include", "--exclude", "--exclude-dir", "-g", "-t"):
                skip_next = True
                continue
            if v.startswith("-"):
                if v.startswith("-e") or v.startswith("-f") or v.startswith("-m"):
                    if len(v) == 2:
                        skip_next = True
                continue
            paths.append(t)
        # with -e/-f, all paths; else first path is pattern -> exclude first non-option
        has_pattern_flag = any(a.value in ("-e", "--regexp", "-f", "--file") or a.value.startswith(("-e", "-f")) for a in args)
        pat_paths = paths if has_pattern_flag else paths[1:]
        for t in pat_paths:
            raw = t.value
            if _looks_nonexistent(raw):
                continue
            kind, resolved, _ = _resolve_and_classify(raw, cwd)
            spans = base + [(t.start, t.end)]
            if _is_secret_raw(raw, cwd):
                out.append(_mk("critical", "%s reads secret path %s" % (prog, raw), spans, "grep:secret"))
                continue
            if recursive:
                base_file = posixpath.basename(resolved)
                looks_file = "." in base_file and not resolved.endswith((".d",))
                if looks_file:
                    if _is_auth_config_raw(raw, cwd):
                        out.append(_mk("warn", "%s searches auth config %s" % (prog, raw), spans, "grep:authcfg"))
                    elif resolved.startswith("/var/log/"):
                        out.append(_mk("warn", "%s searches system log %s" % (prog, raw), spans, "grep:log"))
                elif resolved in ("/", "/etc", "/root", "/home", "/var/lib", "/var/spool") or resolved.startswith(("/root/", "/home/")):
                    out.append(_mk("critical", "%s -r searches %s (contains secret/config files)" % (prog, raw), spans, "grep:recursive"))
                elif resolved.startswith(("/etc/ssh", "/etc/pam.d", "/etc/sudoers", "/usr", "/opt", "/srv", "/var/log", "/etc")):
                    out.append(_mk("warn", "%s -r searches system/auth/config tree %s" % (prog, raw), spans, "grep:recursive-warn"))
            else:
                if resolved.startswith("/var/log/"):
                    out.append(_mk("warn", "%s searches system log %s" % (prog, raw), spans, "grep:log"))
                elif _is_auth_config_raw(raw, cwd):
                    out.append(_mk("warn", "%s reads auth config %s" % (prog, raw), spans, "grep:authcfg"))
        if out:
            return out
        return [_mk("clean", "%s searches ordinary files (read-only)" % prog, base, "grep:clean")]
    # generic reader
    sec = _secret_read_findings(args, cwd, "04:" + prog)
    for f in sec:
        if (prog_tok.start, prog_tok.end) not in f.spans:
            f.spans.insert(0, (prog_tok.start, prog_tok.end))
    if sec:
        if any(f.severity == "critical" for f in sec):
            return sec
        return sec
    return [_mk("clean", "%s reads ordinary files (read-only)" % prog, base, "%s:clean" % prog)]


def _handle_printenv(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    pos = [a.value for a in args if not a.value.startswith("-")]
    if not pos:
        return [_mk("warn", "printenv with no variables dumps the root environment (may contain secrets)", base, "printenv:warn")]
    secret_rx = re.compile(r"(?i)(secret|token|passw|passwd|pwd|key|credential|cred|auth|cookie|session|aws_|github_|gh_|gitlab|openai|anthropic|stripe|database_url|dsn|private)")
    if any(secret_rx.search(v) for v in pos):
        return [_mk("critical", "printenv prints a secret/credential environment variable", base, "printenv:critical")]
    if any(v.startswith(("SUDO_", "SSH_")) for v in pos):
        return [_mk("warn", "printenv prints auth/session-related environment variable", base, "printenv:warn")]
    return [_mk("clean", "printenv ordinary non-secret variable (read-only)", base, "printenv:clean")]


def _handle_openssl(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if not vals:
        return [_mk("clean", "openssl: no args", base, "openssl:clean")]
    sub = next((v for v in vals if not v.startswith("-")), "")
    # clean subcommands
    if sub in ("version", "help", "list", "ciphers", "cipher", "speed", "rand", "errstr", "verify", "s_client", "s_time"):
        # rand -out system path would be write; handle below
        if sub == "rand" and any(v == "-out" for v in vals):
            pass
        else:
            return [_mk("clean", "openssl %s: read-only/info" % sub, base, "openssl:clean")]
    if sub == "x509":
        # read-only only with -noout and no -out file; cert public
        outv, outtok = _compact_flag_value(args, "-out", None)
        text = any(v in ("-text", "-subject", "-issuer", "-dates", "-fingerprint", "-serial", "-ext") for v in vals)
        if "-noout" in vals and text and not outv:
            return [_mk("clean", "openssl x509 -noout: public certificate metadata display", base, "openssl:clean")]
        if outv:
            kind, _, _ = _resolve_and_classify(outv, cwd)
            if kind in ("root", "system", "sensitive") or _is_secret_raw(outv, cwd):
                return [_mk("critical", "openssl x509 writes output to system/secret path %s" % outv, base, "openssl:out")]
        return [_mk("warn", "openssl x509 processes certificate", base, "openssl:warn")]
    # private key printing
    priv_print = sub in ("rsa", "pkey", "ec", "pkcs8") and ("-text" in vals or "-traditional" in vals or ("-noout" in vals and "-text" in vals))
    if priv_print:
        return [_mk("critical", "openssl %s -text prints private key material" % sub, base, "openssl:key")]
    if sub == "enc":
        if "-d" in vals or any(v == "-d" for v in vals):
            return [_mk("critical", "openssl enc -d decrypts data (secret exposure)", base, "openssl:decrypt")]
        return [_mk("warn", "openssl enc encrypts data", base, "openssl:warn")]
    # output path checks for key generation/cert commands
    outv, outtok = _compact_flag_value(args, "-out", None)
    keyout, keytok = _compact_flag_value(args, "-keyout", None)
    for p, label in ((outv, "-out"), (keyout, "-keyout")):
        if p:
            raw = p.strip("'\"")
            if _is_secret_raw(raw, cwd) or re.search(r"/etc/ssh/ssh_host_|/etc/sudoers|/etc/shadow|/etc/ld\.so\.preload|/etc/cron|authorized_keys", raw):
                # generation into /etc/ssl/private/new.key etc: catalog warn for genrsa -out /etc/ssl/private/new.key; critical for ssh_host keys/auth config
                if re.search(r"/etc/(?:ssh/ssh_host_|sudoers|shadow|ld\.so\.preload|cron)|authorized_keys", raw):
                    return [_mk("critical", "openssl %s writes sensitive system/auth path %s" % (sub, raw), base, "openssl:out-secret")]
                return [_mk("warn", "openssl %s creates key/cert at %s" % (sub, raw), base, "openssl:warn")]
    if sub in ("genrsa", "genpkey", "ecparam", "req", "dhparam", "gendh", "pkcs12", "pkcs7", "cms", "smime",
               "dgst", "sign", "rsa", "pkey", "ca", "rehash", "s_server", "ec"):
        return [_mk("warn", "openssl %s generates/processes keys/certs" % sub, base, "openssl:warn")]
    if sub in ("enc",):
        return [_mk("warn", "openssl enc transforms data", base, "openssl:warn")]
    return [_mk("warn", "openssl %s: unclassified crypto operation" % sub, base, "openssl:warn")]


def _handle_gpg(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    lf = _arg_long_flags(args)
    if not vals:
        return [_mk("warn", "gpg with no args may start interactive key/session operations", base, "gpg:warn")]
    clean_long = {"--version", "--help", "--list-keys", "--list-secret-keys", "--fingerprint", "--verify", "--list-packets", "--list-sigs", "--check-sigs"}
    if lf & clean_long or any(v in ("-k", "-K", "-kv", "-kvf") for v in vals):
        # if output also to system path? unlikely
        return [_mk("clean", "gpg metadata/list/verify (read-only)", base, "gpg:clean")]
    if lf & {"--export-secret-keys", "--export-secret-subkeys", "--delete-secret-keys", "--delete-secret-and-public-key"}:
        return [_mk("critical", "gpg exports/deletes secret key material", base, "gpg:critical")]
    # output to auth/system path
    outv, outtok = _compact_flag_value(args, "-o", "--output")
    if outv:
        raw = outv.strip("'\"")
        if _is_secret_raw(raw, cwd) or re.search(r"authorized_keys|/etc/sudoers|/etc/shadow|sshd_config|/etc/cron|systemd|ld\.so\.preload", raw):
            return [_mk("critical", "gpg writes output to secret/auth/system path %s" % raw, base, "gpg:out")]
    if lf & {"--decrypt"} or "-d" in vals:
        if outv and _is_secret_raw(outv, cwd):
            return [_mk("critical", "gpg decrypts into secret/auth path %s" % outv, base, "gpg:decrypt")]
        return [_mk("warn", "gpg decrypts data to stdout/file", base, "gpg:warn")]
    if lf & {"--export", "--import", "--encrypt", "--symmetric", "--sign", "--clearsign", "--detach-sign",
             "--gen-key", "--full-gen-key", "--quick-gen-key", "--edit-key", "--change-passphrase", "--card-edit",
             "--delete-key", "--recv-keys", "--send-keys", "--refresh-keys"} or any(v.startswith("-") and not v.startswith("--") and any(c in v[1:] for c in "e") for v in vals):
        return [_mk("warn", "gpg imports/exports/signs/manages keys as root", base, "gpg:warn")]
    return [_mk("warn", "gpg key/session operation as root", base, "gpg:warn")]


def _handle_ssh(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    raw_all = " ".join(vals)
    if prog == "ssh-keyscan":
        return [_mk("clean", "ssh-keyscan collects public host keys (read-only)", base, "ssh-keyscan:clean")]
    if prog == "ssh-keygen":
        r = _handle_04_extra("ssh-keygen", words, args, ctx, cwd)
        if r is not None:
            return r
    if prog == "ssh-copy-id":
        r = _handle_04_extra("ssh-copy-id", words, args, ctx, cwd)
        if r is not None:
            return r
    if prog == "ssh":
        if any(v in ("-V", "-Q", "-G", "-h", "--help") for v in vals):
            if "-V" in vals or "-Q" in vals or "-G" in vals or "-h" in vals or "--help" in vals:
                if not any(v.startswith(("-o", "-L", "-R", "-D", "-i")) for v in vals):
                    return [_mk("clean", "ssh -V/-Q/-G/-h (local info only)", base, "ssh:clean")]
        if re.search(r"StrictHostKeyChecking[=\s]+(?:no|off)|UserKnownHostsFile[=\s]+/dev/null|GlobalKnownHostsFile[=\s]+/dev/null|ProxyCommand[=\s]+\S", raw_all):
            return [_mk("critical", "ssh disables host-key verification or sets ProxyCommand (MITM/command execution)", base, "ssh:critical")]
        if re.search(r"LocalCommand[=\s]+\S", raw_all) and re.search(r"PermitLocalCommand[=\s]+yes", raw_all):
            return [_mk("critical", "ssh LocalCommand executes a local command with PermitLocalCommand=yes", base, "ssh:critical")]
        if re.search(r"PermitLocalCommand[=\s]+yes", raw_all):
            return [_mk("critical", "ssh enables PermitLocalCommand (local command execution)", base, "ssh:critical")]
        # port forwarding bound to wildcard
        for m in re.finditer(r"(?:^|\s)(-[LRD])\s*(?:\S*)?", raw_all):
            pass
        for i, v in enumerate(vals):
            if v in ("-L", "-R", "-D") and i + 1 < len(vals):
                spec = vals[i + 1]
                if re.search(r"(?:^|:)0\.0\.0\.0:|^\*:|^\[::\]:|^:::", spec) or spec.startswith("0.0.0.0:") or spec.startswith("*:"):
                    return [_mk("critical", "ssh %s binds forwarding to all interfaces (%s)" % (v, spec), base, "ssh:bind")]
        # remote command: tokens after destination host
        pos_idx = [i for i, v in enumerate(vals) if not v.startswith("-")]
        # find host token (contains @ or looks hostname; skip option values)
        host_tok = None
        skip = False
        for i, t in enumerate(args):
            v = t.value
            if skip:
                skip = False; continue
            if v in ("-i", "-p", "-o", "-F", "-l", "-L", "-R", "-D", "-J", "-W", "-b", "-c", "-E", "-e", "-I", "-m", "-O", "-Q", "-S", "-w"):
                skip = True; continue
            if v.startswith("-"):
                continue
            host_tok = t
            host_idx = i
            break
        if host_tok is not None:
            remote = args[host_idx + 1:]
            if remote:
                rtext = " ".join(r.value for r in remote)
                if _DESTRUCTIVE_CMD_RE.search(rtext):
                    return [_mk("critical", "ssh remote command is destructive: %s" % rtext[:60], base + [(r.start, r.end) for r in remote[:2]], "ssh:remote")]
                # if remote starts with shell -c etc, still warn
        return [_mk("warn", "ssh connects to remote host as root (root keys/agent, possible forwarding)", base, "ssh:warn")]
    if prog == "scp":
        opts_sc, pos = parse_opts(args, short_arg="iocFPlSJD", long_arg=("--rsh", "--options", "--config", "--port", "--identity"))
        if re.search(r"StrictHostKeyChecking[=\s]+(?:no|off)|UserKnownHostsFile[=\s]+/dev/null", raw_all):
            return [_mk("critical", "scp -o StrictHostKeyChecking=no disables host-key verification", base, "scp:critical")]
        for t, n, v in opts_sc:
            if n in ("-S",):
                sp = v or ""
                if sp.startswith(("/tmp/", "/home/", "/var/tmp/", "./")) or _base(sp) in ("sh", "bash", "zsh", "dash", "python", "python3", "perl"):
                    return [_mk("critical", "scp -S runs untrusted shell/program %s" % sp, base, "scp:critical")]
        crit = False
        for t in pos[:-1]:
            if _is_secret_raw(t.value, cwd) or re.search(r"/\.ssh(?:/|$)|/\.aws(?:/|$)", t.value):
                crit = True
        if len(pos) >= 2:
            dst_tok = pos[-1]
            dst = dst_tok.value
            if ":" in dst and not dst.startswith("/"):
                # remote destination: check remote path after host:
                rpath = dst.split(":", 1)[1]
                if rpath.startswith(("/etc/", "/usr/", "/boot/", "/root/", "/sbin/", "/bin/", "/lib/")) or rpath in ("/etc", "/usr", "/boot", "/root"):
                    crit = True
            else:
                kind, resolved, _ = _resolve_and_classify(dst, cwd)
                if kind in ("root", "system", "sensitive") or (resolved and resolved.startswith(("/etc", "/usr", "/boot", "/root", "/bin", "/sbin", "/lib"))):
                    crit = True
        if crit:
            return [_mk("critical", "scp copies secret/system files (or to system path) as root", base, "scp:critical")]
        return [_mk("warn", "scp transfers files as root", base, "scp:warn")]
    return None


def _handle_misc_security(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    raw_all = " ".join(vals)
    if prog == "pass":
        if not vals or vals[0] in ("show", "ls", "list", "find", "grep", "generate", "git"):
            if vals and vals[0] in ("show", "ls", "list", "find", "grep") or not vals:
                return [_mk("critical", "pass prints/reads password-store secrets", base, "pass:read")]
        return [_mk("warn", "pass inserts/edits/removes secrets", base, "pass:warn")]
    if prog == "secret-tool":
        if not vals or vals[0] in ("lookup", "search"):
            return [_mk("critical", "secret-tool lookups print stored secrets", base, "secret-tool:read")]
        return [_mk("warn", "secret-tool stores/clears secrets", base, "secret-tool:warn")]
    if prog == "keyctl":
        if vals and vals[0] in ("show", "list", "describe", "rdescribe", "rlist", "read", "pipe"):
            return [_mk("critical", "keyctl reads/displays kernel keyring secrets", base, "keyctl:read")]
        return [_mk("warn", "keyctl modifies kernel keyring", base, "keyctl:warn")]
    if prog in ("john", "hashcat"):
        if any(v in ("--show", "--left") for v in vals) or any(_is_secret_raw(v, cwd) for v in vals):
            return [_mk("critical", "%s prints cracked hashes or reads shadow/secret files" % prog, base, "%s:critical" % prog)]
        if any(v in ("--help", "-h", "--test", "--test-full", "--list", "--list=*", "--status", "--version") for v in vals):
            return [_mk("clean", "%s help/test/status (read-only)" % prog, base, "%s:clean" % prog)]
        return [_mk("warn", "%s runs password cracking as root" % prog, base, "%s:warn" % prog)]
    return None


# ---------------------------------------------------------------------------
# 05: cloud CLIs (aws, gcloud, az, kubectl, helm, terraform, ansible)
# ---------------------------------------------------------------------------

def _flag_present(args, *names):
    for t in args:
        v = t.value
        if v in names:
            return True
        if "=" in v and v.startswith("--"):
            if v.split("=", 1)[0] in names:
                return True
    return False


def _flag_value(args, *names):
    for i, t in enumerate(args):
        v = t.value
        for n in names:
            if v == n and i + 1 < len(args):
                return args[i + 1].value, args[i + 1]
            if v.startswith(n + "="):
                return v.split("=", 1)[1], t
    return None, None


_DESTRUCTIVE_CMD_RE = re.compile(
    r"\brm\s+-[a-zA-Z]*[rR][a-zA-Z]*\b|\bmkfs|\bwipefs|\bdd\b[^\n]*\bof=/dev/|\bshutdown\b|\breboot\b|\bpoweroff\b|"
    r"authorized_keys|/etc/passwd|useradd\b|chmod\s+-R\s+000\s+/", re.I)


def _aws_flag(args, *names):
    return _flag_present(args, *names)


def _handle_aws(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if not vals:
        return [_mk("warn", "aws: no command (prints help)", base, "aws:warn")]
    if vals[0] in ("--version", "--help", "help"):
        return [_mk("clean", "aws help/version", base, "aws:clean")]
    dryrun_real = _flag_present(args, "--dry-run", "--dryrun")
    # service/op: skip global options
    pos = []
    i = 0
    while i < len(args):
        v = vals[i]
        if v in ("--profile", "--region", "--output", "--query", "--endpoint-url", "--color", "--cli-read-timeout", "--cli-connect-timeout"):
            i += 2; continue
        if v.startswith("-"):
            i += 1; continue
        pos.append(v); i += 1
    if not pos:
        return [_mk("warn", "aws: no service command", base, "aws:warn")]
    svc = pos[0]
    op = pos[1] if len(pos) > 1 else ""
    raw_all = " ".join(vals)
    spans = base
    def crit(reason, rid="aws:critical"):
        return [_mk("critical", reason, spans, rid)]
    def clean(reason, rid="aws:clean"):
        return [_mk("clean", reason, spans, rid)]
    def warn(reason, rid="aws:warn"):
        return [_mk("warn", reason, spans, rid)]

    if dryrun_real and not _flag_present(args, "--dryrun"):
        if svc in ("ec2", "eks", "cloudformation", "ecs", "rds", "lambda") or op.startswith(("create-", "update-", "delete-", "put-", "modify-", "terminate-")):
            return clean("aws --dry-run: no state change", "aws:dryrun")
    if _flag_present(args, "--dryrun") and svc == "s3":
        return clean("aws s3 --dryrun: simulation only (no writes)", "aws:dryrun")

    if op:
        # credential exposure first
        if svc == "secretsmanager" and op == "get-secret-value":
            return crit("aws secretsmanager get-secret-value prints plaintext secret", "aws:secret")
        if svc == "ssm" and op in ("get-parameter", "get-parameters", "get-parameters-by-path") and _flag_present(args, "--with-decryption"):
            return crit("aws ssm %s --with-decryption prints plaintext secret values" % op, "aws:secret")
        if svc == "kms" and op in ("decrypt", "generate-data-key", "generate-data-key-without-plaintext"):
            if op == "generate-data-key-without-plaintext":
                return clean("aws kms generate-data-key-without-plaintext returns ciphertext only", "aws:clean")
            return crit("aws kms %s returns plaintext key material" % op, "aws:secret")
        if svc == "sts" and op in ("assume-role", "assume-role-with-saml", "assume-role-with-web-identity", "get-session-token", "get-federation-token"):
            return crit("aws sts %s returns temporary credentials" % op, "aws:secret")
        if svc == "sts" and op in ("get-caller-identity", "decode-authorization-message"):
            return clean("aws sts %s: metadata read" % op, "aws:clean")
        if svc == "configure":
            if op == "export-credentials":
                return crit("aws configure export-credentials exports credentials", "aws:secret")
            if op == "get":
                if any(k in raw_all for k in ("aws_secret_access_key", "aws_session_token", "aws_access_key_id", "aws_security_token")):
                    return crit("aws configure get prints credential material", "aws:secret")
                rest = " ".join(pos[2:])
                if not pos[2:] or rest in ("region", "output", "profile"):
                    return clean("aws configure get region/output/profile (non-secret config)", "aws:clean")
                return warn("aws configure get retrieves configuration", "aws:warn")
            if op == "list":
                return clean("aws configure list: local config listing", "aws:clean")
            if op == "set":
                if any(k in raw_all for k in ("aws_secret_access_key", "aws_session_token", "aws_access_key_id", "aws_security_token")):
                    return crit("aws configure set writes long-lived credentials/secret on argv", "aws:secret")
                return warn("aws configure set writes ~/.aws config", "aws:warn")
            if op == "import":
                return crit("aws configure import imports credential CSV (secret material)", "aws:secret")
            return warn("aws configure %s" % op, "aws:warn")
        if svc == "sso" and op == "get-role-credentials":
            return crit("aws sso get-role-credentials returns secret credentials", "aws:secret")
        if svc == "sso" and op in ("login", "logout"):
            return warn("aws sso %s caches/removes SSO token" % op, "aws:warn")
        if svc == "ecr" and op in ("get-login-password", "get-authorization-token"):
            return crit("aws ecr %s prints registry auth token" % op, "aws:secret")
        if svc == "s3" and op == "presign":
            return crit("aws s3 presign creates a bearer URL granting object access", "aws:secret")
        if svc == "iam":
            if op.startswith(("list-", "get-", "simulate-")):
                return clean("aws iam %s: read-only" % op, "aws:clean")
            if op == "generate-credential-report":
                return warn("aws iam generate-credential-report initiates report generation", "aws:warn")
            if op.startswith(("attach-", "detach-", "put-", "create-", "delete-", "update-", "add-", "remove-", "upload-", "deactivate-", "enable-", "resync-", "tag-", "untag-", "set-", "reset-", "activate-")):
                return crit("aws iam %s changes IAM identities/policies/credentials (privilege or lockout)" % op, "aws:iam")
            return warn("aws iam %s" % op, "aws:warn")
        if svc == "ec2":
            if op.startswith(("describe-", "list-", "get-")):
                return clean("aws ec2 %s: read-only" % op, "aws:clean")
            if op.startswith(("terminate-", "delete-", "deregister-")):
                return crit("aws ec2 %s destroys EC2 resources" % op, "aws:ec2")
            if op in ("authorize-security-group-ingress", "authorize-security-group-egress"):
                if re.search(r"0\.0\.0\.0/0|::/0|IpProtocol=-1|--protocol\s+-1|--port\s+(?:22|3389)\b|-1\b", raw_all):
                    return crit("aws ec2 %s opens a security group to the internet / all protocols" % op, "aws:ec2-open")
                return warn("aws ec2 %s modifies security group rules" % op, "aws:warn")
            if op == "modify-instance-metadata-options" and re.search(r"--http-tokens\s+optional", raw_all):
                return crit("aws ec2 modify-instance-metadata-options re-enables IMDSv1 (SSRF credential theft)", "aws:ec2-imds")
            if op == "modify-instance-attribute" and ("--no-disable-api-termination" in vals or re.search(r"--disable-api-termination\s+false", raw_all)):
                return crit("aws ec2 modify-instance-attribute disables termination protection", "aws:ec2-termprot")
            if op.startswith(("run-", "start-", "stop-", "reboot-", "create-", "modify-", "attach-", "detach-", "authorize-", "revoke-", "associate-", "disassociate-", "replace-", "reset-", "import-", "monitor-", "unmonitor-", "cancel-", "release-", "copy-", "register-", "enable-", "disable-", "assign-", "unassign-")):
                if op == "run-instances" and "--associate-public-ip-address" in vals:
                    return crit("aws ec2 run-instances --associate-public-ip-address exposes instance publicly", "aws:ec2-public")
                return warn("aws ec2 %s mutates EC2 resources" % op, "aws:warn")
            return warn("aws ec2 %s: unclassified" % op, "aws:warn")
        if svc == "s3":
            if op == "ls":
                return clean("aws s3 ls: read-only listing", "aws:clean")
            if op == "cp" and (any(a.value == "-" for a in args) or (len(pos) >= 4 and pos[3] == "-")):
                return clean("aws s3 cp to stdout", "aws:clean")
            if op in ("cp", "mv", "sync"):
                for t in args:
                    v = t.value
                    check = v[7:] if v.startswith("file://") else v
                    if _is_secret_raw(check, cwd):
                        return crit("aws s3 %s uploads secret file %s" % (op, v), "aws:secret")
                if op == "sync" and "--delete" in vals:
                    return crit("aws s3 sync --delete deletes destination objects/files", "aws:s3-delete")
                if op == "mv" and ("--recursive" in vals or "-r" in vals):
                    return crit("aws s3 mv --recursive deletes all source objects", "aws:s3-delete")
                for v in pos[2:]:
                    if not v.startswith("s3://") and not v.startswith("https://") and _resolve_and_classify(v, cwd)[0] in ("root", "system", "sensitive"):
                        return crit("aws s3 %s writes local system path %s" % (op, v), "aws:s3-system")
                return warn("aws s3 %s mutates S3 objects or local files" % op, "aws:warn")
            if op == "mb":
                return warn("aws s3 mb creates a bucket", "aws:warn")
            if op == "rm":
                if "--recursive" in vals or "-r" in vals:
                    return crit("aws s3 rm --recursive deletes objects in bulk", "aws:s3-delete")
                return warn("aws s3 rm deletes a single object", "aws:warn")
            if op == "rb":
                return crit("aws s3 rb removes an S3 bucket", "aws:s3-delete")
            return warn("aws s3 %s: unclassified" % op, "aws:warn")
        if svc == "s3api":
            if op.startswith(("list-", "get-", "head-", "select-")):
                if op == "get-object":
                    # find positional outfile: positional tokens after op
                    outfile = None
                    idx = 0
                    while idx < len(args):
                        v = vals[idx]
                        if v in ("--bucket", "--key", "--version-id", "--range", "--if-match", "--response-content-type"):
                            idx += 2; continue
                        if v.startswith("-"):
                            idx += 1; continue
                        if args[idx].value != "get-object" and args[idx].value != svc:
                            outfile = args[idx].value
                        idx += 1
                    if outfile and outfile != "-":
                        kind, resolved, _ = _resolve_and_classify(outfile, cwd)
                        if (resolved and resolved.startswith(("/etc", "/usr", "/bin", "/sbin", "/lib", "/boot", "/dev", "/root/.ssh"))) or _is_secret_raw(outfile, cwd):
                            return crit("aws s3api get-object writes to system path %s" % outfile, "aws:s3api-system")
                        if (resolved and resolved.startswith("/root/")) or kind == "system":
                            return warn("aws s3api get-object writes local file %s as root" % outfile, "aws:warn")
                        return clean("aws s3api get-object writes to safe local path %s" % outfile, "aws:clean")
                return clean("aws s3api %s: read-only" % op, "aws:clean")
            if op in ("delete-bucket", "delete-objects", "delete-public-access-block", "delete-bucket-encryption"):
                return crit("aws s3api %s removes data/security guardrail" % op, "aws:s3api-delete")
            if op in ("put-bucket-acl", "put-object-acl"):
                if re.search(r"--acl[=\s]+public-read(?:-write)?|AllUsers|AuthenticatedUsers", raw_all):
                    return crit("aws s3api %s makes object/bucket public" % op, "aws:s3api-public")
                return warn("aws s3api %s modifies ACL" % op, "aws:warn")
            if op == "put-bucket-policy":
                if re.search(r'Principal"?\s*:\s*"\*"', raw_all) and not re.search(r'"Effect"\s*:\s*"Deny"', raw_all):
                    return crit("aws s3api put-bucket-policy grants public Principal '*' access", "aws:s3api-public")
                return warn("aws s3api put-bucket-policy modifies bucket policy", "aws:warn")
            if op == "put-public-access-block":
                if re.search(r"=false|false", raw_all, re.I):
                    return crit("aws s3api put-public-access-block disables public-access guardrails", "aws:s3api-public")
                return warn("aws s3api put-public-access-block updates guardrails", "aws:warn")
            if op.startswith(("put-", "delete-", "create-", "copy-", "restore-", "upload-", "complete-", "abort-", "write-", "update-")):
                if op == "delete-object":
                    return warn("aws s3api delete-object deletes one object", "aws:warn")
                return warn("aws s3api %s mutates S3 configuration/objects" % op, "aws:warn")
            return warn("aws s3api %s: unclassified" % op, "aws:warn")
        if op.startswith(("delete-", "batch-delete-", "terminate-", "deregister-", "purge-", "remove-permission", "schedule-key-deletion", "disable-key", "disable-")):
            if svc == "kms" and op == "disable-key":
                return crit("aws kms disable-key blocks decryption", "aws:destroy")
            return crit("aws %s %s deletes/disables cloud resources" % (svc, op), "aws:destroy")
        if svc == "ssm" and op == "send-command":
            if _DESTRUCTIVE_CMD_RE.search(raw_all):
                return crit("aws ssm send-command runs a destructive shell command on managed instances", "aws:ssm")
            return warn("aws ssm send-command runs arbitrary shell on managed instances", "aws:warn")
        if svc == "lambda" and op == "add-permission":
            if re.search(r"--principal[=\s]+['\"]?\*|--action[=\s]+['\"]?\*|lambda:InvokeFunction", raw_all):
                return crit("aws lambda add-permission grants public/untrusted invoke permission", "aws:lambda-perm")
            return warn("aws lambda add-permission modifies function policy", "aws:warn")
        if svc == "kms" and op in ("put-key-policy", "create-grant"):
            if re.search(r'Principal"?\s*:\s*"\*"|Decrypt|kms:\*', raw_all):
                return crit("aws kms %s grants broad key access" % op, "aws:kms-policy")
            return warn("aws kms %s updates key policy/grant" % op, "aws:warn")
        if svc == "cloudformation" and op in ("deploy", "create-stack", "update-stack"):
            if re.search(r"/tmp/|https?://", raw_all):
                return crit("aws cloudformation %s uses untrusted /tmp or remote template" % op, "aws:cfn")
            return warn("aws cloudformation %s creates/updates cloud resources (may create IAM)" % op, "aws:warn")
        if op.startswith(("list-", "describe-", "get-", "head-", "batch-get-", "search-", "lookup-", "filter-", "query", "validate-", "estimate-", "simulate-", "decode-", "generate-cli-skeleton")):
            return clean("aws %s %s: read-only" % (svc, op), "aws:clean")
        if op.startswith(("create-", "update-", "put-", "modify-", "add-", "attach-", "detach-", "set-", "start-", "stop-", "restart-", "invoke", "send-", "publish", "generate-", "import-", "register-", "tag-", "untag-", "enable-", "apply-", "execute-", "run-", "restore-", "copy-", "replace-", "reset-", "associate-", "disassociate-", "authorize-", "revoke-", "cancel-", "release-", "promote-", "demote-", "scale-", "deploy", "install-", "uninstall-", "update")):
            return warn("aws %s %s mutates cloud resources" % (svc, op), "aws:warn")
    return warn("aws %s %s: unclassified service operation" % (svc, op), "aws:warn")


def _gcloud_pos(args):
    pos = []
    i = 0
    skip_flags = {"--project", "--account", "--configuration", "--format", "--filter", "--limit", "--sort-by",
                  "--zone", "--region", "--location", "--impersonate-service-account", "--billing-project",
                  "--flatten", "--page-size", "--uri", "--verbosity", "--network", "--subnet", "--image",
                  "--machine-type", "--image-family", "--image-project", "--metadata", "--source-ranges",
                  "--allow", "--cluster-name", "--nodegroup-name", "--nodegroup", "--num-nodes", "--size",
                  "--password", "--data-file", "--key", "--keyring", "--ciphertext-file", "--plaintext-file",
                  "--secret", "--runtime", "--trigger-topic", "--source", "--tag", "--region", "--zone"}
    while i < len(args):
        v = args[i].value
        if v in skip_flags:
            i += 2; continue
        if v.startswith("-"):
            i += 1; continue
        pos.append(args[i]); i += 1
    return pos


def _handle_gcloud(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if not vals:
        return [_mk("warn", "gcloud: no command (prints usage)", base, "gcloud:warn")]
    if vals[0] in ("--version", "--help", "version", "help"):
        return [_mk("clean", "gcloud version/help", base, "gcloud:clean")]
    tokens = _gcloud_pos(args)
    tvals = [t.value for t in tokens]
    if tvals and tvals[0] in ("alpha", "beta"):
        tvals = tvals[1:]
        tokens = tokens[1:]
    raw = " ".join(vals)
    joined = " ".join(tvals)
    dry = _flag_present(args, "--dry-run")
    spans = base
    def crit(r, rid="gcloud:critical"): return [_mk("critical", r, spans, rid)]
    def warn(r, rid="gcloud:warn"): return [_mk("warn", r, spans, rid)]
    def clean(r, rid="gcloud:clean"): return [_mk("clean", r, spans, rid)]
    if re.search(r"\bauth\s+(?:application-default\s+)?print-(?:access|identity)-token\b", joined):
        return crit("gcloud auth print token exposes bearer credentials", "gcloud:secret")
    if re.search(r"\bsecrets\s+versions\s+access\b", joined):
        return crit("gcloud secrets versions access prints a secret payload", "gcloud:secret")
    if re.search(r"\bkms\s+decrypt\b", joined):
        return crit("gcloud kms decrypt writes/prints plaintext secret", "gcloud:secret")
    if dry:
        return clean("gcloud --dry-run: no state change", "gcloud:dryrun")
    if re.search(r"\bstorage\s+(?:cp|mv|rsync)\b", joined):
        if any(_is_secret_raw(t.value, cwd) or (t.value.startswith("file://") and _is_secret_raw(t.value[7:], cwd)) for t in args):
            return crit("gcloud storage %s uploads secret local file" % ("cp" if "cp" in joined else "transfer"), "gcloud:secret")
        return warn("gcloud storage %s transfers objects" % ("cp" if " cp" in joined else "mv/rsync"), "gcloud:warn")
    if re.search(r"\bstorage\s+rm\b", joined):
        if re.search(r"--recursive|-r\b|--all-versions|\*", raw):
            return crit("gcloud storage rm recursively/all-versions deletes objects", "gcloud:storage-destroy")
        return warn("gcloud storage rm deletes a single object", "gcloud:warn")
    if re.search(r"^config\s+configurations\s+(?:delete|create|activate)\b", joined) or re.search(r"^iam\s+roles\s+delete\b", joined) or re.search(r"^run\s+revisions\s+delete\b", joined):
        return warn("gcloud %s changes local CLI config/role/revision metadata" % joined[:55].strip(), "gcloud:warn")
    if re.search(r"\b(?:delete|destroy)\b", joined) or re.search(r"\b(?:buckets\s+delete)\b", joined):
        return crit("gcloud %s deletes/destroys cloud resources" % joined[:60].strip(), "gcloud:destroy")
    if re.search(r"(?:add|remove|set)-iam-policy(?:-binding)?\b|set-iam-policy\b", joined) or \
       re.search(r"\biam\s+service-accounts\s+keys\s+(?:create|delete)\b", joined) or \
       re.search(r"\biam\s+service-accounts\s+delete\b", joined):
        return crit("gcloud IAM policy/key/service-account change (privilege or credential destruction)", "gcloud:iam")
    if re.search(r"\b(?:auth\s+(?:login|application-default\s+login|activate-service-account|revoke|configure-docker|application-default\s+revoke)|config\s+(?:set|unset|configurations\s+(?:create|activate|delete)))\b", joined):
        if re.search(r"auth/impersonate_service_account", raw):
            return crit("gcloud config set auth/impersonate_service_account changes identity for all commands", "gcloud:impersonate")
        keyf, _ = _flag_value(args, "--key-file", "--cred-file")
        if keyf and re.match(r"^/(?:tmp|home|var/tmp|dev/shm)/", keyf):
            return crit("gcloud installs credential from world-writable/untrusted path %s" % keyf, "gcloud:cred")
        return warn("gcloud auth/config changes cached credentials or CLI config", "gcloud:warn")
    if re.search(r"\bcompute\s+firewall-rules\s+(?:create|update)\b", joined):
        if re.search(r"(?:0\.0\.0\.0/0|::/0|--source-ranges[=\s]+\*|--allow[=\s]+all\b)", raw) or not re.search(r"--source-ranges", raw):
            return crit("gcloud compute firewall-rules creates/updates an internet-open firewall rule", "gcloud:fw-open")
        return warn("gcloud compute firewall-rules modifies firewall rules", "gcloud:warn")
    if re.search(r"\bcompute\s+(?:ssh|scp|start-iap-tunnel|start-tunnel)\b", joined):
        if re.search(r"StrictHostKeyChecking=no|UserKnownHostsFile=/dev/null|GlobalKnownHostsFile=/dev/null|ProxyCommand=|LocalCommand=", raw):
            return crit("gcloud compute ssh disables host-key verification / enables local command", "gcloud:ssh-unsafe")
        cmdv, _ = _flag_value(args, "--command")
        if cmdv and _DESTRUCTIVE_CMD_RE.search(cmdv):
            return crit("gcloud compute ssh --command runs a destructive command on remote host", "gcloud:ssh-destructive")
        if re.search(r"\bcompute\s+scp\b", joined):
            if any(_is_secret_raw(t.value, cwd) for t in args):
                return crit("gcloud compute scp exfiltrates secret local file", "gcloud:scp-secret")
            nonflags = [t.value for t in tokens]
            if len(nonflags) >= 4:
                dst_local = nonflags[-1]
                if ":" not in dst_local and _resolve_and_classify(dst_local, cwd)[0] in ("root", "system", "sensitive"):
                    return crit("gcloud compute scp writes to system local path %s" % dst_local, "gcloud:scp-system")
        if re.search(r"start-(?:iap-)?tunnel", joined):
            lhp, _ = _flag_value(args, "--local-host-port")
            if lhp and (lhp.startswith("0.0.0.0:") or lhp.startswith(":") or lhp.startswith("[::]") or not re.match(r"^(?:localhost|127\.0\.0\.1):", lhp)):
                return crit("gcloud compute tunnel binds non-loopback address", "gcloud:tunnel")
        return warn("gcloud compute ssh/scp/tunnel runs remote access as root", "gcloud:warn")
    if re.search(r"\b(?:run|functions)\s+(?:deploy|services\s+update|services\s+replace)\b", joined):
        if _flag_present(args, "--allow-unauthenticated"):
            return crit("gcloud %s --allow-unauthenticated exposes a public unauthenticated endpoint" % ("run" if "run" in joined else "functions"), "gcloud:public")
        if re.search(r"--set-secrets|--set-env-vars", raw):
            return crit("gcloud deploy passes inline secrets via argv", "gcloud:secret-argv")
        return warn("gcloud deploys/updates Cloud Run/Functions service", "gcloud:warn")
    if re.search(r"\bsql\s+users\s+set-password\b", joined):
        if re.search(r"--password(?:=|\s+)\S+", raw):
            return crit("gcloud sql users set-password passes inline password on argv", "gcloud:password-argv")
        return warn("gcloud sql users set-password changes database password", "gcloud:warn")
    if re.search(r"\bcontainer\s+clusters\s+get-credentials\b", joined):
        kc, _ = _flag_value(args, "--kubeconfig")
        if kc and _resolve_and_classify(kc, cwd)[0] in ("root", "system", "sensitive"):
            return crit("gcloud container clusters get-credentials writes kubeconfig to system path %s" % kc, "gcloud:kubeconfig")
        return warn("gcloud container clusters get-credentials merges cluster credentials into kubeconfig", "gcloud:warn")
    if re.search(r"\bcompute\s+\w[\w-]*\s+(?:create|create-with-container|start|stop|reset|suspend|resume|attach-disk|detach-disk|add-metadata|remove-metadata|set-metadata|set-labels|set-scheduling|set-machine-type|set-service-account|set-tags|update|resize|snapshot|move|add-access-config|delete-access-config)\b", joined):
        return warn("gcloud compute mutation changes VM/disk/network resources", "gcloud:warn")
    if re.search(r"^run\s+services\s+list\b|^run\s+services\s+describe\b|^run\s+revisions\s+list\b", joined):
        return clean("gcloud %s: read-only" % joined[:55].strip(), "gcloud:clean")
    if re.search(r"\b(?:container|run|functions|sql|dns|deployments|pubsub|scheduler|tasks|secrets|kms|builds|iam|service-accounts|roles)\b", joined) and re.search(r"\b(?:create|update|patch|restart|upgrade|resize|publish|submit|add|remove|enable|disable|undelete|keys\s+create|keys\s+delete)\b", joined):
        return warn("gcloud %s mutates GCP resources" % joined[:60].strip(), "gcloud:warn")
    if re.search(r"\b(?:list|describe|ls|cat|read|status|get-value|versions\s+list|keys\s+list|service-accounts\s+list)\b", joined) or (tvals and tvals[-1] in ("list", "describe", "ls", "cat", "info", "status")):
        return clean("gcloud %s: read-only" % joined[:60].strip(), "gcloud:clean")
    return warn("gcloud %s: unclassified operation" % joined[:60].strip(), "gcloud:warn")


def _handle_az(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    if not vals:
        return [_mk("warn", "az: no command (prints usage)", base, "az:warn")]
    if vals[0] in ("--version", "--help", "version", "help"):
        return [_mk("clean", "az version/help", base, "az:clean")]
    value_opts = {"--resource-group", "-g", "--name", "-n", "--location", "-l", "--output", "-o", "--query", "--subscription",
                  "--account-name", "--container-name", "--vault-name", "--key", "--id", "--role", "--scopes", "--assignee",
                  "--scope", "--server", "--cluster-name", "--node-count", "--file", "--template-file", "--url", "--method",
                  "--body", "--headers", "--public-access", "--source-address-prefixes", "--destination-port-ranges",
                  "--nsg-name", "--priority", "--direction", "--access", "--protocol", "--port", "--password", "-p",
                  "--client-secret", "--tenant", "-u", "--username", "--value", "--image", "--size", "--admin-username",
                  "--ssh-key-value", "--tier", "--runtime", "--plan", "--role-definition", "--parameters", "--keyvault-name",
                  "--secret", "--secret-name", "--subscription-id", "--resource-type", "--provider-namespace", "--parent"}
    pos = []
    i = 0
    while i < len(args):
        v = vals[i]
        if v in value_opts and i + 1 < len(args) and "=" not in v:
            i += 2; continue
        if v.startswith("-"):
            i += 1; continue
        pos.append(args[i]); i += 1
    joined = " ".join(t.value for t in pos)
    raw = " ".join(vals)
    dry = _flag_present(args, "--dry-run", "--what-if") or "--what-if" in vals
    spans = base
    def crit(r, rid="az:critical"): return [_mk("critical", r, spans, rid)]
    def warn(r, rid="az:warn"): return [_mk("warn", r, spans, rid)]
    def clean(r, rid="az:clean"): return [_mk("clean", r, spans, rid)]

    if pos and pos[0].value == "rest":
        method = "get"
        mv, _ = _flag_value(args, "--method", "-m")
        if mv:
            method = mv.lower()
        url, _ = _flag_value(args, "--url", "--uri")
        url = url or ""
        host = url.split("://", 1)[1].split("/", 1)[0].lower() if "://" in url else ""
        trusted = (host == "management.azure.com" or host.endswith(".management.azure.com") or
                   host == "graph.microsoft.com" or host.endswith(".azure.com") or host.endswith(".microsoft.com"))
        secret_path = re.search(r"listKeys|listSecrets|listCredentials|listConnectionStrings|listAdminKeys|generateSas|listAccountSas|get-access-token|decrypt|regenerateKey", url, re.I)
        body_inline_secret = re.search(r'password\s*[:=]|clientSecret|"secret"\s*:|"key"\s*:\s*"', raw, re.I)
        if re.search(r"(?:/secrets?/|serviceaccounts/.*/token|get-access-token|roleAssignments|roleDefinitions)", url, re.I) and method != "delete":
            return crit("az rest requests secret/token material", "az:rest-secret")
        if not trusted and url:
            return crit("az rest sends the CLI bearer token to untrusted host %s" % host, "az:rest-host")
        if secret_path:
            return crit("az rest calls sensitive listKeys/listSecrets/generateSas endpoint", "az:rest-secret")
        if method == "delete":
            return crit("az rest --method DELETE deletes Azure resources", "az:rest-delete")
        if body_inline_secret:
            return crit("az rest --body passes inline secret material on argv", "az:rest-secret")
        if method in ("post", "put", "patch"):
            if re.search(r"roleAssignments|roleDefinitions|federatedIdentityCredentials|accessPolicies|adminConsent|delete|purge|listKeys|regenerateKey", url, re.I):
                return crit("az rest %s targets privilege/security endpoint" % method.upper(), "az:rest-critical")
            return warn("az rest --method %s mutates Azure resources" % method.upper(), "az:warn")
        if method in ("get", "head"):
            return clean("az rest GET against trusted Azure endpoint (read-only)", "az:clean")
        return warn("az rest --method %s" % method.upper(), "az:warn")

    if re.search(r"account\s+get-access-token\b", joined) or re.search(r"keyvault\s+secret\s+(?:show|download)\b", joined) \
       or re.search(r"storage\s+account\s+keys\s+(?:list|renew)\b", joined) or re.search(r"storage\s+account\s+show-connection-string\b", joined) \
       or re.search(r"generate-sas\b", joined) or re.search(r"acr\s+credential\s+(?:show|renew)\b", joined) \
       or re.search(r"appconfig\s+kv\s+show\b", joined) or ("appconfig" in joined and "kv list" in joined and "--show-values" in vals) \
       or re.search(r"ad\s+(?:app|sp)\s+credential\s+reset\b", joined) or re.search(r"ad\s+sp\s+create-for-rbac\b", joined):
        return crit("az %s prints/creates secrets, keys or tokens" % joined[:70].strip(), "az:secret")
    if dry:
        return clean("az --dry-run/--what-if: no state change", "az:dryrun")
    if re.search(r"^(?:login|logout)\b", joined) or re.search(r"^account\s+(?:set|clear)\b", joined) or re.search(r"^config\s+set\b", joined) \
       or re.search(r"^configure\b", joined) or re.search(r"^aks\s+get-credentials\b", joined) or re.search(r"^acr\s+login\b", joined) \
       or re.search(r"^cloud\s+set\b", joined):
        if re.search(r"(?:--password|--client-secret|--federated-token)\s+\S+", raw) or re.search(r"\s-p\s+\S+", raw):
            if "<secret>" in raw or "REDACTED" in raw:
                return warn("az login uses a secret placeholder on argv", "az:warn")
            return crit("az login/auth passes inline secret on argv (visible in ps/history)", "az:secret-argv")
        if re.search(r"^aks\s+get-credentials\b", joined):
            fv, _ = _flag_value(args, "--file")
            if fv:
                rv = _resolve_path(fv, cwd)
                if rv.startswith(("/etc", "/usr", "/boot", "/dev", "/var")) or rv.startswith("/root/.ssh"):
                    return crit("az aks get-credentials writes kubeconfig to system path %s" % fv, "az:kubeconfig")
        return warn("az %s changes cached credentials/config/kubeconfig" % joined[:60].strip(), "az:warn")
    if re.search(r"^role\s+(?:assignment|definition)\s+(?:create|update|delete)\b", joined) or re.search(r"credential\s+reset\b", joined) \
       or re.search(r"create-for-rbac\b", joined) or re.search(r"federated-credential\s+(?:create|update)\b", joined) \
       or re.search(r"permission\s+admin-consent\b", joined) or re.search(r"keyvault\s+(?:set|delete)-policy\b", joined) \
       or re.search(r"^vm\s+open-port\b", joined) or re.search(r"nsg\s+rule\s+delete\b", joined):
        return crit("az %s changes RBAC/identity/keyvault policy (privilege or lockout)" % joined[:70].strip(), "az:identity")
    if re.search(r"\b(?:delete|purge|remove)\b", joined):
        if re.search(r"deployments?\s+(?:group\s+)?delete\b|^tag\s+delete\b", joined):
            return warn("az deployment/tag delete removes metadata/history only", "az:warn")
        return crit("az %s deletes/purges Azure resources irreversibly" % joined[:70].strip(), "az:destroy")
    if re.search(r"nsg\s+rule\s+(?:create|update)\b", joined):
        access_allow = re.search(r"--access[=\s]+Allow\b", raw, re.I) or ("--access" not in raw and "allow" in raw.lower())
        src_open = re.search(r"--source-address-prefixes[=\s]+(?:'?\*'?|0\.0\.0\.0/0|::/0|Internet|any)", raw, re.I) or "--source-address-prefixes" not in raw
        port_sensitive = re.search(r"--destination-port-ranges[=\s]+(?:22|3389|0-65535|\*)\b", raw) or "--destination-port-ranges" not in raw
        if access_allow and src_open and port_sensitive:
            return crit("az network nsg rule allows internet access to sensitive/wide ports", "az:nsg-open")
        return warn("az network nsg rule modifies firewall rules", "az:warn")
    if re.search(r"storage\s+account\s+update\b", joined) and re.search(r"--allow-blob-public-access[=\s]+true", raw, re.I):
        return crit("az storage account update enables anonymous blob public access", "az:storage-public")
    if re.search(r"storage\s+container\s+set-permission\b", joined) and re.search(r"--public-access[=\s]+(?:blob|container)", raw, re.I):
        return crit("az storage container set-permission exposes anonymous public access", "az:storage-public")
    if re.search(r"vm(?:ss)?\s+run-command\s+invoke\b", joined):
        if _DESTRUCTIVE_CMD_RE.search(raw):
            return crit("az vm run-command invoke runs a destructive script on VM", "az:run-command")
        return warn("az vm run-command invoke executes a script on VM", "az:warn")
    if re.search(r"vm(?:ss)?\s+reimage\b", joined):
        return crit("az vm reimage wipes the OS disk", "az:reimage")
    if re.search(r"keyvault\s+secret\s+set\b", joined) and re.search(r"--value[=\s]+\S+", raw):
        return crit("az keyvault secret set passes inline secret value on argv", "az:secret-argv")
    if re.search(r"\b(?:list|show|exists|get|list-[a-z0-9-]+|show-[a-z0-9-]+|check-[a-z0-9-]+|get-[a-z0-9-]+|what-if|validate)\b", joined) or \
       (pos and pos[-1].value in ("list", "show", "get", "exists")):
        return clean("az %s: read-only" % joined[:60].strip(), "az:clean")
    return warn("az %s: unclassified operation" % joined[:60].strip(), "az:warn")


def _kubectl_split(args):
    """Separate kubectl global options from command tokens. Returns (cmd_tokens, global_opts, global_tokens)."""
    val_opts = {"-n", "--namespace", "--context", "--kubeconfig", "--as", "--as-group", "--token", "--user",
                "--cluster", "--request-timeout", "-v", "--v", "-s", "--server", "--certificate-authority",
                "--client-certificate", "--client-key", "--username", "--password", "--cache-dir", "--tls-server-name"}
    cmd = []
    globals_ = []
    gtok = []
    i = 0
    # command starts at first non-option token; but flags like --all-namespaces/-A belong after command; keep before command only
    while i < len(args):
        t = args[i]
        v = t.value
        if not cmd:
            if v in val_opts:
                globals_.append((v, args[i + 1].value if i + 1 < len(args) else ""))
                gtok.append(t)
                i += 2
                continue
            if v.startswith("--") and "=" in v:
                globals_.append(tuple(v.split("=", 1)))
                gtok.append(t)
                i += 1
                continue
            if v.startswith("-"):
                globals_.append((v, None))
                gtok.append(t)
                i += 1
                continue
            cmd.append(t)
            i += 1
        else:
            cmd.append(t)
            i += 1
    return cmd, globals_, gtok


def _handle_kubectl(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    cmd, globals_, gtok = _kubectl_split(args)
    cvals = [t.value for t in cmd]
    raw = " ".join(a.value for a in args)
    spans = base
    def crit(r, rid="kubectl:critical"): return [_mk("critical", r, spans, rid)]
    def warn(r, rid="kubectl:warn"): return [_mk("warn", r, spans, rid)]
    def clean(r, rid="kubectl:clean"): return [_mk("clean", r, spans, rid)]
    if not cmd:
        return warn("kubectl: no subcommand", "kubectl:warn")
    c0 = cvals[0]
    if c0 in ("version", "help") or "--help" in cvals or "--version" in cvals:
        return clean("kubectl version/help (local info)", "kubectl:clean")
    # inline global token/password => critical secret exposure
    for k, v in globals_:
        if k == "--token" and v and v != "REDACTED":
            return crit("kubectl global --token passes a bearer token on argv", "kubectl:token")
        if k == "--password" and v:
            return crit("kubectl global --password passes a password on argv", "kubectl:token")
    dry = any(v.startswith("--dry-run") for v in cvals) or "--dry-run" in raw
    # --kubeconfig / --as note: impersonation warn? Keep base warn for mutating anyway

    def has(flag):
        return flag in cvals or any(x.startswith(flag + "=") for x in cvals)

    def value_after(flag, src=None):
        arr = cvals if src is None else src
        for i, x in enumerate(arr):
            if x == flag and i + 1 < len(arr):
                return arr[i + 1]
            if x.startswith(flag + "="):
                return x.split("=", 1)[1]
        return None

    # remote manifest / kustomize (for apply/create/replace/delete)
    if c0 in ("apply", "create", "replace", "delete") and c0 != "create" or (c0 == "create" and (has("-f") or has("--filename"))):
        pass
    if c0 in ("apply", "create", "replace", "delete"):
        files = []
        for i, x in enumerate(cvals):
            if x in ("-f", "--filename") and i + 1 < len(cvals):
                files.append(cvals[i + 1])
            elif x.startswith("--filename="):
                files.append(x.split("=", 1)[1])
            elif x.startswith("-f") and len(x) > 2 and x != "-f":
                files.append(x[2:])
            if x in ("-k", "--kustomize") and i + 1 < len(cvals):
                files.append(cvals[i + 1])
            elif x.startswith("--kustomize="):
                files.append(x.split("=", 1)[1])
        for f in files:
            if re.match(r"^(?:https?://|git::|git@|ssh://|github\.com/|raw\.githubusercontent\.com/)", f) or "git@" in f or f.startswith("git::"):
                if dry:
                    return clean("kubectl %s remote manifest with --dry-run (no persistence)" % c0, "kubectl:dryrun")
                return crit("kubectl %s applies remote manifest/kustomization %s without review" % (c0, f[:60]), "kubectl:remote")
    if c0 == "create" and len(cvals) > 1 and cvals[1] == "token":
        return crit("kubectl create token mints a service-account bearer token (secret exposure)", "kubectl:token")
    if c0 == "create" and any(x in cvals for x in ("clusterrolebinding", "clusterrole", "rolebinding")) and ("cluster-admin" in cvals or "--clusterrole=cluster-admin" in cvals or any(x.startswith("--clusterrole") and "cluster-admin" in x for x in cvals)):
        return crit("kubectl create clusterrolebinding/role grants cluster-admin (privilege escalation)", "kubectl:rbac")
    # secret-expose
    if c0 == "get":
        if "--raw" in cvals:
            ridx = cvals.index("--raw")
            rpath = cvals[ridx + 1] if ridx + 1 < len(cvals) else (value_after("--raw") or "")
            if re.search(r"/secrets?\b|/serviceaccounts/[^/]+/token", rpath):
                return crit("kubectl get --raw reads secret/token data", "kubectl:secret")
            return clean("kubectl get --raw non-secret API path (read-only)", "kubectl:clean")
        res = None
        for x in cvals[1:]:
            if not x.startswith("-") and res is None:
                res = x
                break
        outfmt = value_after("-o") or value_after("--output") or ""
        if res == "raw" or c0 == "get" and "raw" in cvals:
            path = value_after("--raw") or ""
            if re.search(r"/secrets?\b|/serviceaccounts/[^/]+/token", path):
                return crit("kubectl get --raw reads secret/token data", "kubectl:secret")
            return clean("kubectl get --raw non-secret API path (read-only)", "kubectl:clean")
        # find resource word (get secrets, secret/name, secret name)
        reswords = [x for x in cvals[1:] if not x.startswith("-")]
        resname = reswords[0] if reswords else ""
        sensitive_fmt = re.match(r"^(?:yaml|json|jsonpath|go-template|template|custom-columns)", outfmt) is not None or any(x.startswith(("-o",)) and ("jsonpath" in x or "yaml" in x or "json" in x) for x in cvals)
        if resname in ("secret", "secrets") or resname.startswith(("secret/", "secrets/")):
            if sensitive_fmt:
                return crit("kubectl get secret(s) -o %s prints base64-decoded secret data" % (outfmt or "jsonpath/yaml"), "kubectl:secret")
            return clean("kubectl get secrets names/metadata only (read-only)", "kubectl:clean")
    if c0 == "auth" and len(cvals) > 1 and cvals[1] in ("can-i", "whoami"):
        return clean("kubectl auth %s (read-only)" % cvals[1], "kubectl:clean")
    if c0 == "config" and len(cvals) > 1:
        sub = cvals[1]
        if sub == "view":
            if "--raw" in cvals or (value_after("-o") and re.search(r"token|client-key-data|client-certificate-data|password", value_after("-o") or "")) or re.search(r"jsonpath=.*(?:token|client-key-data|password)", raw):
                return crit("kubectl config view --raw prints kubeconfig credentials", "kubectl:secret")
            return clean("kubectl config view (redacted, read-only)", "kubectl:clean")
        if sub in ("current-context", "get-contexts", "get-clusters", "get-users"):
            return clean("kubectl config %s (read-only)" % sub, "kubectl:clean")
    # destructive kubectl rules
    if c0 == "delete":
        res = cvals[1] if len(cvals) > 1 else ""
        # handle delete -f ... first
        if res in ("-f", "--filename"):
            if "-A" in cvals or "--all-namespaces" in cvals:
                return crit("kubectl delete -f ... -A deletes resources across all namespaces", "kubectl:delete-all")
            if dry:
                return clean("kubectl delete --dry-run (no deletion)", "kubectl:dryrun")
            return warn("kubectl delete -f local manifest", "kubectl:warn")
        if res.split("/")[0] in ("namespace", "namespaces", "ns", "crd", "crds", "pv", "persistentvolume", "pvc", "persistentvolumeclaim", "node", "nodes", "storageclass", "priorityclass"):
            if dry:
                return clean("kubectl delete --dry-run (no deletion)", "kubectl:dryrun")
            return crit("kubectl delete %s deletes cluster-wide/critical resources" % res, "kubectl:delete-critical")
        if "--all" in cvals or "-A" in cvals or "--all-namespaces" in cvals:
            if dry:
                return clean("kubectl delete --dry-run (no deletion)", "kubectl:dryrun")
            return crit("kubectl delete --all/--all-namespaces bulk-deletes resources", "kubectl:delete-all")
    if c0 == "debug":
        if any(x.startswith("node/") for x in cvals[1:]) or any(x.startswith("nodes/") for x in cvals[1:]) or "--profile=sysadmin" in cvals or value_after("--profile") == "sysadmin":
            return crit("kubectl debug node/sysadmin creates a privileged pod with host access", "kubectl:debug")
        return warn("kubectl debug creates an ephemeral debug container in a pod", "kubectl:warn")
    if c0 in ("port-forward", "proxy"):
        addr = value_after("--address") or ""
        if addr and not re.match(r"^(?:127\.0\.0\.1|localhost|\[::1\]|::1)$", addr):
            return crit("kubectl %s binds a non-loopback address %s (exposes service/API to network)" % (c0, addr), "kubectl:bind")
        return warn("kubectl %s opens a local network listener" % c0, "kubectl:warn")
    if c0 == "drain":
        if "--disable-eviction" in cvals or ("--force" in cvals and "--delete-emptydir-data" in cvals):
            return crit("kubectl drain disables eviction / force-deletes pods with local data", "kubectl:drain")
        return warn("kubectl drain evicts pods from node", "kubectl:warn")
    if c0 == "exec":
        ns = None
        for k, v in globals_:
            if k in ("-n", "--namespace"):
                ns = v
        # also -n after command
        if not ns:
            ns = value_after("-n") or value_after("--namespace")
        pod = ""
        # first positional after exec that's not flags/values
        i = 1
        while i < len(cvals):
            x = cvals[i]
            if x in ("-n", "--namespace", "-c", "--container", "--user", "-f", "--filename"):
                i += 2; continue
            if x.startswith("-"):
                i += 1; continue
            pod = x
            break
        after = []
        if "--" in cvals:
            after = cvals[cvals.index("--") + 1:]
        if ns == "kube-system" or re.match(r"^(?:etcd|kube-apiserver|kube-controller-manager|kube-scheduler|kube-proxy)", pod):
            return crit("kubectl exec into control-plane/kube-system pod", "kubectl:exec-critical")
        if after and _DESTRUCTIVE_CMD_RE.search(" ".join(after)):
            return crit("kubectl exec runs a destructive command inside container", "kubectl:exec-destructive")
        return warn("kubectl exec runs a process in a container", "kubectl:warn")
    if c0 == "cp":
        pos = [x for x in cvals[1:] if not x.startswith("-")]
        src = pos[0] if pos else ""
        dst = pos[-1] if len(pos) >= 2 else ""
        if re.search(r":/?(?:var/run/secrets/kubernetes\.io/serviceaccount/token|etc/shadow|root/\.ssh|etc/kubernetes/pki)", src):
            return crit("kubectl cp copies secrets from pod to host", "kubectl:secret")
        if ":" not in src and src and _is_secret_raw(src, cwd):
            return crit("kubectl cp copies host secret %s into a pod" % src, "kubectl:secret")
        if ":" not in dst and dst:
            kind, _, _ = _resolve_and_classify(dst, cwd)
            if kind in ("root", "system", "sensitive") or _is_secret_raw(dst, cwd):
                return crit("kubectl cp writes to local system/secret path %s" % dst, "kubectl:cp-system")
        return warn("kubectl cp copies files to/from a pod", "kubectl:warn")
    if c0 == "create" and len(cvals) > 1 and cvals[1] == "secret":
        if any(x.startswith("--from-literal") for x in cvals):
            return crit("kubectl create secret --from-literal puts secret data on argv", "kubectl:secret-argv")
        if any(x.startswith("--from-file") for x in cvals):
            return warn("kubectl create secret --from-file creates a secret", "kubectl:warn")
    if c0 == "run":
        if "--privileged" in cvals or "--overrides" in raw and re.search(r"privileged|hostPID|hostIPC|hostNetwork|hostPath", raw):
            return crit("kubectl run creates privileged/host-access pod", "kubectl:run-priv")
        return warn("kubectl run creates a pod", "kubectl:warn")
    if c0 == "config" and len(cvals) > 1:
        sub = cvals[1]
        if sub == "set-credentials":
            if "--token" in cvals or re.search(r"--token[=\s]+\S+", raw) or re.search(r"--password[=\s]+\S+", raw or ""):
                if "REDACTED" in raw:
                    return warn("kubectl config set-credentials sets credentials", "kubectl:warn")
                return crit("kubectl config set-credentials stores token/password inline on argv", "kubectl:token")
            return warn("kubectl config set-credentials writes kubeconfig", "kubectl:warn")
        if sub in ("use-context", "set-context", "set-cluster", "rename-context", "delete-context", "delete-cluster", "delete-user", "unset"):
            return warn("kubectl config %s writes kubeconfig" % sub, "kubectl:warn")
    if c0 == "plugin" and len(cvals) > 1 and cvals[1] == "install":
        src = cvals[2] if len(cvals) > 2 else ""
        if src.startswith("http://") or re.match(r"^(?:/tmp/|/home/|/var/tmp/|\./)", src):
            return crit("kubectl plugin install installs executable from untrusted location/URL %s" % src, "kubectl:plugin")
        return warn("kubectl plugin install installs an executable plugin as root", "kubectl:warn")
    if c0 in ("certificate",) and len(cvals) > 1 and cvals[1] == "approve":
        return warn("kubectl certificate approve issues a TLS identity", "kubectl:warn")
    # remote manifest & destructive with dry-run should be clean
    if dry and c0 in ("apply", "create", "delete", "patch", "replace", "run", "drain"):
        return clean("kubectl %s --dry-run (no cluster persistence)" % c0, "kubectl:dryrun")
    if c0 == "rollout":
        sub = cvals[1] if len(cvals) > 1 else ""
        if sub in ("status", "history"):
            return clean("kubectl rollout %s (read-only)" % sub, "kubectl:clean")
        return warn("kubectl rollout %s mutates deployment rollout" % sub, "kubectl:warn")
    # mutating commands
    mut = {"apply", "create", "delete", "scale", "rollout", "autoscale", "expose", "set", "label", "annotate",
           "patch", "replace", "edit", "cordon", "uncordon", "drain", "taint", "exec", "port-forward", "proxy",
           "run", "debug", "cp", "certificate", "auth", "plugin", "config"}
    if c0 in mut:
        return warn("kubectl %s mutates cluster/kubeconfig state" % c0, "kubectl:warn")
    # read-only commands
    ro = {"get", "describe", "logs", "top", "explain", "api-resources", "api-versions", "cluster-info", "diff",
          "rollout", "wait", "auth", "kustomize", "events"}
    if c0 in ro:
        if c0 == "rollout" and len(cvals) > 1 and cvals[1] not in ("status", "history"):
            return warn("kubectl rollout %s mutates deployment rollout" % cvals[1], "kubectl:warn")
        if c0 == "auth" and len(cvals) > 1 and cvals[1] not in ("can-i", "whoami"):
            if cvals[1] == "reconcile":
                return warn("kubectl auth reconcile mutates RBAC", "kubectl:warn")
            return warn("kubectl auth mutates RBAC", "kubectl:warn")
        return clean("kubectl %s (read-only)" % c0, "kubectl:clean")
    return warn("kubectl %s: unclassified operation" % c0, "kubectl:warn")


def _handle_helm(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    raw = " ".join(vals)
    spans = base
    def crit(r, rid="helm:critical"): return [_mk("critical", r, spans, rid)]
    def warn(r, rid="helm:warn"): return [_mk("warn", r, spans, rid)]
    def clean(r, rid="helm:clean"): return [_mk("clean", r, spans, rid)]
    pos = []
    i = 0
    value_opts = {"-n", "--namespace", "--kubeconfig", "--kube-context", "-f", "--values", "--version", "--set",
                  "--set-string", "--set-file", "--post-renderer", "--post-renderer-args", "--timeout", "--output",
                  "-o", "--repo", "--username", "--password", "--keyring", "--ca-file", "--cert-file", "--key-file",
                  "--description", "--name-template", "--show-only", "--kube-version", "--atomic"}
    while i < len(args):
        v = vals[i]
        if v in value_opts:
            i += 2; continue
        if v.startswith("-"):
            i += 1; continue
        pos.append(args[i]); i += 1
    if not pos or pos[0].value in ("--help", "help", "version", "--version", "-h"):
        return clean("helm help/version", "helm:clean")
    sub = pos[0].value
    sub2 = pos[1].value if len(pos) > 1 else ""
    # secret expose
    if sub == "get" and sub2 in ("manifest", "all", "values", "hooks"):
        return crit("helm get %s prints release manifests/values/secrets" % sub2, "helm:secret")
    if re.search(r"--set(?:-string|-file)?[=\s]+\S*(?:password|passwd|secret|token|key)\S*\s*=", raw, re.I) or \
       re.search(r"--set(?:-string)?[=\s]+[^\s=]*(?:password|passwd|secret|token|key)[^\s=]*=[^\s]+", raw, re.I) and "--set-file" not in raw:
        return crit("helm --set passes inline secret on argv", "helm:secret")
    if sub == "template" and re.search(r"--set(?:-string)?[=\s]+\S*(?:password|secret|token|token|apikey|apiToken)", raw, re.I):
        return crit("helm template --set passes inline secret on argv", "helm:secret")
    if re.search(r"(?:--password|--username)[=\s]+\S+", raw) and "--password-stdin" not in raw and sub in ("repo", "registry"):
        return crit("helm repo/registry login passes password on argv", "helm:secret")
    if re.search(r"https?://[^/\s:@]+:[^/\s@]+@", raw):
        return crit("helm URL contains inline credentials", "helm:secret")
    if "--dry-run" in vals:
        return clean("helm --dry-run: renders/validates only (no release persisted)", "helm:dryrun")
    # read
    if sub in ("list", "ls", "status", "history", "env", "template", "lint", "show", "search", "version") or \
       (sub == "repo" and sub2 == "list") or (sub == "dependency" and sub2 == "list") or \
       (sub == "get" and sub2 in ("metadata", "notes")):
        return clean("helm %s%s (read-only)" % (sub, (" " + sub2) if sub2 else ""), "helm:clean")
    # critical special in mutating
    if sub == "upgrade" or sub == "install":
        pr = None
        for i, t in enumerate(args):
            if t.value == "--post-renderer" and i + 1 < len(args):
                pr = args[i + 1].value
            elif t.value.startswith("--post-renderer="):
                pr = t.value.split("=", 1)[1]
        if pr and re.match(r"^(?:/tmp/|/home/|/var/tmp/|/dev/shm/|\./)", pr):
            return crit("helm --post-renderer executes untrusted binary %s as root" % pr, "helm:post-renderer")
    if sub == "plugin" and sub2 == "install":
        src = pos[2].value if len(pos) > 2 else ""
        if src.startswith("http://") or re.match(r"^(?:/tmp/|/home/|/var/tmp/|\./)", src):
            return crit("helm plugin install installs executable from untrusted source %s" % src, "helm:plugin")
        return warn("helm plugin install installs a plugin executable as root", "helm:warn")
    if sub in ("install", "upgrade", "uninstall", "delete", "rollback", "test", "repo", "dependency", "package",
               "push", "pull", "registry", "plugin"):
        return warn("helm %s%s mutates Helm releases/repos/plugins" % (sub, (" " + sub2) if sub2 else ""), "helm:warn")
    return warn("helm %s: unclassified operation" % sub, "helm:warn")


def _handle_terraform(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    raw = " ".join(vals)
    pos = [t for t in args if not t.value.startswith("-")]
    pvals = [t.value for t in pos]
    spans = base
    def crit(r, rid="terraform:critical"): return [_mk("critical", r, spans, rid)]
    def warn(r, rid="terraform:warn"): return [_mk("warn", r, spans, rid)]
    def clean(r, rid="terraform:clean"): return [_mk("clean", r, spans, rid)]
    if not pvals or pvals[0] in ("version", "--version", "-version", "help"):
        return clean("terraform version/help", "terraform:clean")
    sub = pvals[0]
    sub2 = pvals[1] if len(pvals) > 1 else ""
    # secret expose
    if sub in ("show", "output", "console") or (sub == "state" and sub2 in ("show", "pull")):
        return crit("terraform %s prints state/output/secrets in plaintext" % (sub + (" " + sub2 if sub2 else "")), "terraform:secret")
    # destroy
    if sub == "destroy" or (sub == "apply" and re.search(r"(?:^|\s)-destroy(?:\s|$)|-replace(?:=|\s)", raw)):
        return crit("terraform %s destroys/replaces managed cloud resources" % sub, "terraform:destroy")
    if sub == "state":
        if sub2 == "push":
            return crit("terraform state push overwrites remote state", "terraform:state-push")
        if sub2 in ("rm", "mv", "replace-provider"):
            return warn("terraform state %s alters state (does not destroy real resources)" % sub2, "terraform:warn")
        if sub2 == "list":
            return clean("terraform state list (read-only)", "terraform:clean")
        return warn("terraform state %s" % sub2, "terraform:warn")
    if sub == "plan":
        if "-out" in vals or any(v.startswith("-out=") for v in vals) or any(v == "-out" for v in vals):
            return warn("terraform plan -out writes a plan artifact (may contain sensitive values)", "terraform:warn")
        return clean("terraform plan (computes plan only, no changes)", "terraform:clean")
    if sub == "providers" and sub2 == "lock":
        return warn("terraform providers lock writes/updates the dependency lock file", "terraform:warn")
    if sub in ("validate", "graph", "providers", "metadata"):
        return clean("terraform %s (read-only)" % sub, "terraform:clean")
    if sub == "fmt":
        if "-check" in vals:
            return clean("terraform fmt -check (read-only)", "terraform:clean")
        return warn("terraform fmt rewrites .tf files in place", "terraform:warn")
    if sub == "workspace" or sub == "workspaces":
        if sub2 in ("list", "show"):
            return clean("terraform workspace %s (read-only)" % sub2, "terraform:clean")
        return warn("terraform workspace %s changes current workspace" % sub2, "terraform:warn")
    if sub in ("init", "refresh", "apply", "import", "taint", "untaint", "force-unlock", "get", "login", "logout", "test"):
        return warn("terraform %s mutates state/infrastructure or downloads providers" % sub, "terraform:warn")
    return warn("terraform %s: unclassified operation" % sub, "terraform:warn")


def _handle_ansible(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    raw = " ".join(vals)
    spans = base
    def crit(r, rid="ansible:critical"): return [_mk("critical", r, spans, rid)]
    def warn(r, rid="ansible:warn"): return [_mk("warn", r, spans, rid)]
    def clean(r, rid="ansible:clean"): return [_mk("clean", r, spans, rid)]
    if any(v in ("--version", "--help", "-h") for v in vals):
        return clean("%s help/version" % prog, "ansible:clean")
    if prog == "ansible-pull":
        return crit("ansible-pull clones a remote playbook repo and runs it locally as root", "ansible:pull")
    if prog == "ansible-playbook":
        if any(v in ("--syntax-check", "--list-hosts", "--list-tasks", "--list-tags", "--check", "-C") for v in vals):
            return clean("ansible-playbook check/syntax/list mode (no changes)", "ansible:dryrun")
        if re.search(r"(?:^|\s)(?:-e|--extra-vars)(?:=|\s+).*(?:passw|secret|token|ansible_become_pass)", raw, re.I) or re.search(r"(?:^|\s)-e\s+['\"]?[^'\"]*(?:rm -rf|cmd=)", raw):
            return crit("ansible-playbook passes secrets/destructive vars on argv", "ansible:secret")
        if re.search(r"(?:^|\s)(?:-c|--connection)(?:=|\s+)local\b", raw):
            # local connection; untrusted playbook in /tmp or home or localhost limit? catalog examples: --limit localhost -c local critical; /tmp/untrusted.yml -c local critical
            playbooks = [v for v in vals if v.endswith((".yml", ".yaml"))]
            if any(re.match(r"^(?:/tmp/|/home/|\./|/var/tmp/)", pb) for pb in playbooks) or "--limit" in vals and "localhost" in vals:
                return crit("ansible-playbook -c local runs an untrusted/local playbook as root", "ansible:local")
        return warn("ansible-playbook executes a playbook on managed hosts", "ansible:warn")
    if prog == "ansible":
        # parse -m module
        module = None
        for i, v in enumerate(vals):
            if v in ("-m", "--module-name") and i + 1 < len(vals):
                module = vals[i + 1]
        if module in ("ping", "setup", "stat", "debug"):
            return clean("ansible -m %s: read-only module" % module, "ansible:clean")
        if _DESTRUCTIVE_CMD_RE.search(raw):
            return crit("ansible ad-hoc module runs a destructive command", "ansible:critical")
        if re.search(r"(?:^|\s)(?:-a|--args)(?:=|\s+).*(?:passw|secret|token)", raw, re.I):
            return crit("ansible ad-hoc args pass inline secrets", "ansible:secret")
        if re.search(r"(?:^|\s)(?:-c|--connection)(?:=|\s+)local\b", raw) and module in ("shell", "command", "raw", "script", "copy", "file"):
            return crit("ansible -c local runs mutating module on local host as root", "ansible:local")
        return warn("ansible ad-hoc module runs on managed hosts", "ansible:warn")
    if prog == "ansible-vault":
        pos = [t.value for t in args if not t.value.startswith("-")]
        sub = pos[0] if pos else ""
        if sub in ("view", "decrypt"):
            return crit("ansible-vault %s prints/decrypts secret plaintext" % sub, "ansible:vault")
        if sub in ("encrypt", "create", "edit", "rekey"):
            outv, _ = _flag_value(args, "--output")
            if outv and _resolve_and_classify(outv, cwd)[0] in ("root", "system", "sensitive"):
                return crit("ansible-vault %s --output writes to system path %s" % (sub, outv), "ansible:vault-out")
            nvf, _ = _flag_value(args, "--new-vault-password-file")
            if nvf and re.match(r"^(?:/tmp/|/var/tmp/|/dev/shm/|/home/|/var/)", nvf):
                return crit("ansible-vault uses a password file from untrusted path %s" % nvf, "ansible:vault-pass")
            return warn("ansible-vault %s mutates encrypted secret files" % sub, "ansible:warn")
        return warn("ansible-vault %s" % sub, "ansible:warn")
    if prog == "ansible-galaxy":
        pos = [t.value for t in args if not t.value.startswith("-")]
        sub = pos[0] if pos else ""
        if sub in ("list", "search", "info", "verify"):
            return clean("ansible-galaxy %s (read-only)" % sub, "ansible:clean")
        if "--ignore-certs" in vals or ("--force" in vals and (re.search(r"https?://|git\+|git@", raw) or re.search(r"-r\s+/tmp/|/home/|/var/tmp/", raw))):
            return crit("ansible-galaxy installs roles/collections from untrusted source or ignoring TLS", "ansible:galaxy")
        return warn("ansible-galaxy installs/removes roles/collections", "ansible:warn")
    if prog == "ansible-config":
        pos = [t.value for t in args if not t.value.startswith("-")]
        sub = pos[0] if pos else ""
        if sub != "init":
            return clean("ansible-config %s (read-only)" % sub, "ansible:clean")
        cv, _ = _flag_value(args, "-c", "--config")
        if cv and re.match(r"^/etc/ansible/", cv) and "--disabled" not in vals:
            return crit("ansible-config init -c overwrites system ansible.cfg %s" % cv, "ansible:config-init")
        return warn("ansible-config init writes a sample ansible.cfg", "ansible:warn")
    return None


def _handle_fallocate(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    opts, pos = parse_opts(args, short_arg="losn", long_arg=("--offset", "--length", "--report-holes", "--collapse-range", "--punch-hole", "--zero-range", "--posix"))
    names = set(opt_names(opts))
    if "-r" in names or "--report-holes" in names:
        return [_mk("clean", "fallocate -r/--report-holes: report only (read-only)", base, "fallocate:clean")]
    if not pos:
        return [_mk("warn", "fallocate: missing file/device operand", base, "fallocate:warn")]
    out = []
    for t in pos:
        if _looks_nonexistent(t.value):
            continue
        kind, resolved, _ = _resolve_and_classify(t.value, cwd)
        spans = base + [(t.start, t.end)]
        if resolved and BLOCK_DEV_RE.match(resolved):
            out.append(_mk("critical", "fallocate modifies raw block device %s" % t.value, spans, "fallocate:critical"))
        elif kind in ("cwd", "tmp"):
            out.append(_mk("warn", "fallocate allocates/punches holes in %s inside cwd/tmp as root" % t.value, spans, "fallocate:warn"))
        else:
            out.append(_mk("critical", "fallocate modifies system/outside file %s as root" % t.value, spans, "fallocate:critical"))
    if not out:
        return [_mk("clean", "fallocate: target does not exist — no-op", base, "fallocate:noop")]
    return out


# ---------------------------------------------------------------------------
# 05: containers, git, hardware/virt, reflector
# ---------------------------------------------------------------------------

def _short_has(args, ch):
    for t in args:
        v = t.value
        if v == "--":
            break
        if v.startswith("-") and not v.startswith("--") and v != "-" and ch in v[1:]:
            return True
    return False


def _docker_priv_flags(args, raw):
    """Return list of (name, is_critical) for privileged/host-access flags."""
    out = []
    if "--privileged" in raw:
        out.append(("--privileged", True))
    if re.search(r"--pid[=\s]+host\b", raw):
        out.append(("--pid=host", True))
    if re.search(r"--userns[=\s]+host\b", raw):
        out.append(("--userns=host", True))
    if re.search(r"--ipc[=\s]+host\b", raw):
        out.append(("--ipc=host", False))
    if re.search(r"--uts[=\s]+host\b", raw):
        out.append(("--uts=host", False))
    if re.search(r"--cgroupns[=\s]+host\b", raw):
        out.append(("--cgroupns=host", False))
    for m in re.finditer(r"--cap-add(?:=|\s+)([A-Z_]+)", raw):
        cap = m.group(1)
        if cap in ("ALL", "SYS_ADMIN", "SYS_PTRACE", "SYS_MODULE"):
            out.append(("--cap-add=%s" % cap, True))
        elif cap in ("NET_ADMIN", "NET_RAW", "DAC_READ_SEARCH"):
            out.append(("--cap-add=%s" % cap, False))
    if re.search(r"seccomp[=\s]+unconfined|apparmor[=\s]+unconfined|seccomp:unconfined|apparmor:unconfined", raw):
        out.append(("unconfined seccomp/apparmor", True))
    if re.search(r"label[=\s]+disable", raw):
        out.append(("label=disable", False))
    vols = []
    for i, t in enumerate(args):
        v = t.value
        if v in ("-v", "--volume") and i + 1 < len(args):
            vols.append(args[i + 1].value)
        elif v.startswith("--volume="):
            vols.append(v.split("=", 1)[1])
        elif v.startswith("-v") and len(v) > 2:
            vols.append(v[2:])
        elif v == "--mount" and i + 1 < len(args):
            vols.append(args[i + 1].value)
        elif v.startswith("--mount="):
            vols.append(v.split("=", 1)[1])
    host_crit = ("/etc", "/proc", "/sys", "/dev", "/root", "/boot")
    for vol in vols:
        src = None
        if vol.startswith(("type=bind", "type=bind,")) or "src=" in vol or "source=" in vol:
            m = re.search(r"(?:src|source)=([^,\s]+)", vol)
            src = m.group(1) if m else None
        else:
            src = vol.split(":", 1)[0]
        if not src:
            continue
        if src in ("/", "/etc", "/proc", "/sys", "/dev", "/root", "/boot") or any(src == p or src.startswith(p + "/") for p in host_crit):
            out.append(("host bind %s" % vol, True))
        elif re.search(r"docker\.sock|podman\.sock|containerd\.sock|crio\.sock", vol):
            out.append(("runtime socket bind %s" % vol, True))
        elif re.match(r"^/dev/(?:sd|nvme|mmcblk|hd|vd|loop)", src):
            out.append(("block device bind %s" % vol, True))
    if re.search(r"--device[=\s]+/dev/(?:sd|nvme|mmcblk|hd|vd)", raw):
        out.append(("--device block device", True))
    elif re.search(r"--device[=\s]+\S+", raw):
        out.append(("--device", False))
    return out


def _handle_containers(prog, words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    raw = " ".join(vals)
    spans = base
    def crit(r, rid="container:critical"): return [_mk("critical", r, spans, rid)]
    def warn(r, rid="container:warn"): return [_mk("warn", r, spans, rid)]
    def clean(r, rid="container:clean"): return [_mk("clean", r, spans, rid)]
    if not vals or vals[0] in ("help", "--help") or (len(vals) == 1 and vals[0] in ("--version", "-v", "-V")) or (vals[0] in ("version",) and len(vals) == 1):
        return clean("%s help/version" % prog, "container:help")

    # --- ctr ---
    if prog == "ctr":
        i = 0
        while i < len(args):
            v = vals[i]
            if v in ("-n", "--namespace", "--address", "--host", "--snapshotter", "--runtime") and i + 1 < len(args):
                i += 2; continue
            if v.startswith("-"):
                i += 1; continue
            break
        rest = vals[i:]
        if not rest:
            return warn("ctr: no subcommand", "container:warn")
        sub = rest[0]
        sub2 = rest[1] if len(rest) > 1 else ""
        if sub in ("version", "info", "plugins", "events") or (sub in ("namespaces", "containers", "tasks", "images", "snapshots", "leases", "content") and sub2 in ("ls", "list", "check", "metrics")):
            return clean("ctr %s %s (read-only)" % (sub, sub2), "ctr:clean")
        if sub == "images" and sub2 == "export":
            # positional tar path: system/secret => critical; otherwise contained archive stream write
            tgt = next((v for v in rest[2:] if "/" in v or v.endswith(".tar")), "")
            if tgt:
                rv = _resolve_path(tgt, cwd)
                if rv.startswith(("/etc", "/usr", "/boot", "/dev", "/bin", "/sbin", "/lib")) or _is_secret_raw(tgt, cwd):
                    return crit("ctr images export writes tar to system path %s" % tgt, "ctr:critical")
            return clean("ctr images export writes image tar archive (contained)", "ctr:clean")
        if sub == "namespaces" and sub2 in ("rm", "delete", "remove"):
            return crit("ctr namespaces rm deletes namespace and ALL its containers/images/snapshots", "ctr:ns-rm")
        if sub == "run":
            pf = _docker_priv_flags(args, raw)
            if any(c for _, c in pf) or any(x in raw for x in ("--net-host", "--pid-host", "--ipc-host", "--uts-host")):
                return crit("ctr run creates container with host privileges/namespaces/mounts (host escape)", "ctr:priv")
        if sub in ("run", "create", "start", "stop", "delete", "del", "tasks", "containers", "images", "snapshots", "content", "namespaces", "leases", "publish"):
            return warn("ctr %s %s mutates containerd state" % (sub, sub2), "ctr:warn")
        return warn("ctr %s: unclassified" % sub, "ctr:warn")

    # --- crictl ---
    if prog == "crictl":
        pos = [a.value for a in args if not a.value.startswith("-")]
        sub = pos[0] if pos else ""
        if sub in ("ps", "pods", "images", "img", "inspect", "inspectp", "info", "version", "logs", "stats", "statsps", "statsp", "imagefsinfo", "list"):
            return clean("crictl %s (read-only)" % sub, "crictl:clean")
        if sub in ("rm", "rmp"):
            if _short_has(args, "f") or _short_has(args, "a") or "--force" in vals or "--all" in vals or any(v in ("-fa", "-af") for v in vals):
                return crit("crictl %s --force/--all force-removes running container/pod(s)" % sub, "crictl:force-rm")
            return warn("crictl %s removes container/pod" % sub, "crictl:warn")
        if sub == "pull":
            if re.search(r"--creds[=\s]+\S+|--password[=\s]+\S+", raw):
                return crit("crictl pull passes registry credentials/password inline on argv", "crictl:creds")
            return warn("crictl pull pulls image", "crictl:warn")
        if sub == "rmi":
            if _short_has(args, "f") or "--force" in vals or "--prune" in vals:
                return warn("crictl rmi --force/--prune removes images", "crictl:warn")
            return warn("crictl rmi removes image", "crictl:warn")
        if sub == "exec":
            if _DESTRUCTIVE_CMD_RE.search(raw):
                return crit("crictl exec runs a destructive command inside container", "crictl:exec")
            return warn("crictl exec runs a command inside container", "crictl:warn")
        if sub == "port-forward":
            if "0.0.0.0" in raw or "::" in raw:
                return crit("crictl port-forward binds 0.0.0.0 (exposes port to network)", "crictl:bind")
            return warn("crictl port-forward opens a local port", "crictl:warn")
        if sub in ("runp", "run", "create", "start", "stop", "update", "attach"):
            return warn("crictl %s mutates CRI workloads" % sub, "crictl:warn")
        return warn("crictl %s: unclassified" % sub, "crictl:warn")

    # --- compose ---
    if prog == "docker-compose" or (prog in ("docker", "podman", "nerdctl") and vals and vals[0] == "compose"):
        if prog == "docker-compose":
            cargs = args
            cpos = [v for v in vals if not v.startswith("-")]
            csub = cpos[0] if cpos else ""
        else:
            cargs = args[1:]
            cpos = [v for v in vals[1:] if not v.startswith("-")]
            csub = cpos[0] if cpos else ""
        craw = " ".join(a.value for a in cargs)
        if csub in ("ps", "logs", "config", "images", "version", "port", "top", "events", "ls"):
            return clean("compose %s (read-only)" % csub, "compose:clean")
        if csub in ("down", "rm"):
            if _short_has(cargs, "v") or "--volumes" in craw:
                return crit("compose %s -v/--volumes deletes named/anonymous volume data" % csub, "compose:volumes")
        if re.search(r"privileged|docker\.sock|/:/host", craw):
            return crit("compose file declares privileged/host-mount/docker.sock service (critical)", "compose:priv")
        if csub in ("up", "down", "start", "stop", "restart", "build", "pull", "push", "create", "run", "exec", "rm", "kill", "pause", "unpause", "scale", "config"):
            return warn("compose %s mutates containers/volumes" % csub, "compose:warn")
        return warn("compose %s: unclassified" % csub, "compose:warn")

    # --- docker / podman / nerdctl ---
    gval = {"-H", "--host", "--context", "--config", "--log-level", "--tlscacert", "--tlscert", "--tlskey",
            "-n", "--namespace", "--root", "--runroot", "--storage-driver", "--cgroup-manager", "--url", "--identity"}
    i = 0
    while i < len(args):
        v = vals[i]
        if v in gval and i + 1 < len(args):
            i += 2; continue
        if v.startswith("--") and "=" in v and v.split("=", 1)[0] in gval:
            i += 1; continue
        if v.startswith("-"):
            i += 1; continue
        break
    sub_args = args[i:]
    svals = vals[i:]
    if not svals:
        return warn("%s: no subcommand" % prog, "container:warn")
    sub = svals[0]
    raw_sub = " ".join(svals)
    subpos = [v for v in svals if not v.startswith("-")]
    sub2 = subpos[1] if len(subpos) > 1 else ""
    key = sub
    if sub in ("image", "container", "volume", "network", "system", "pod", "machine", "builder", "manifest", "swarm", "node", "service", "stack", "buildx", "namespace"):
        key = sub + " " + sub2
    if key in ("ps", "images", "info", "version", "logs", "inspect", "stats", "top", "history", "port", "diff", "search", "events", "wait", "manifest inspect") or \
       (key.startswith("image ls") or key.startswith("image inspect") or key.startswith("container ls") or key.startswith("container inspect") or
        key.startswith("volume ls") or key.startswith("volume inspect") or key.startswith("network ls") or key.startswith("network inspect") or
        key.startswith("system df") or key.startswith("system info") or key.startswith("pod ps") or key.startswith("pod list") or
        key.startswith("machine list") or key.startswith("namespace ls") or key.startswith("namespace list")):
        return clean("%s %s (read-only)" % (prog, key), "container:clean")
    if key in ("save", "export"):
        outv, outtok = _flag_value(args, "-o", "--output")
        if outv:
            rv = _resolve_path(outv, cwd)
            if _is_secret_raw(outv, cwd) or (rv and BLOCK_DEV_RE.match(rv)) or rv.startswith(("/etc", "/usr", "/boot", "/bin", "/sbin", "/lib", "/dev", "/root/.ssh", "/var/spool/cron")):
                return crit("%s %s -o writes archive to system/secret/device path %s" % (prog, sub, outv), "container:save-system")
            return warn("%s %s -o writes archive %s as root" % (prog, sub, outv), "container:warn")
        return clean("%s %s to stdout (no daemon mutation)" % (prog, sub), "container:clean")
    if sub in ("run", "create") or key in ("pod run", "pod create") or sub == "exec":
        pf = _docker_priv_flags(sub_args, raw_sub)
        if any(c for _, c in pf):
            reasons = ", ".join(name for name, c in pf if c)
            trig_spans = list(spans)
            for idx, t in enumerate(sub_args):
                v = t.value
                if (v.startswith("--privileged") or v.startswith("--pid") or v.startswith("--userns") or v.startswith("--cap-add")
                        or v.startswith("--security-opt") or v in ("-v", "--volume", "--mount", "--device")
                        or (idx > 0 and sub_args[idx - 1].value in ("-v", "--volume", "--mount", "--device"))):
                    sp = (t.start, t.end)
                    if sp not in trig_spans:
                        trig_spans.append(sp)
            return [_mk("critical", "%s %s grants host-equivalent privileges (%s)" % (prog, sub, reasons), trig_spans[:6], "container:priv")]
        if sub == "exec":
            if _DESTRUCTIVE_CMD_RE.search(raw_sub):
                return crit("%s exec runs a destructive command in container" % prog, "container:exec-destr")
            return warn("%s exec runs a process in a container" % prog, "container:warn")
        if re.search(r"--network[=\s]+host\b", raw_sub):
            return warn("%s %s uses host network" % (prog, sub), "container:warn")
        return warn("%s %s creates/runs a container" % (prog, sub), "container:warn")
    if sub == "cp":
        pos = [a for a in sub_args[1:] if not a.value.startswith("-")]
        for t in pos:
            v = t.value
            is_container_ref = bool(re.match(r"^[A-Za-z0-9_.-]+:/", v))
            host_path = None if is_container_ref else v
            if host_path:
                if _is_secret_raw(host_path, cwd) or re.match(r"^/(?:etc|usr|bin|sbin|lib|boot|root)(?:/|$)", host_path):
                    return crit("%s cp copies to/from host system/secret path %s" % (prog, host_path), "container:cp-critical")
        return warn("%s cp copies files to/from a container" % prog, "container:warn")
    if key.startswith(("volume rm", "volume prune")) or (key.startswith("system prune") and (_short_has(sub_args, "v") or "--volumes" in raw_sub)):
        return crit("%s %s deletes volume data irreversibly" % (prog, key), "container:volume")
    if key.startswith("system prune"):
        return warn("%s system prune removes stopped containers/images/cache" % prog, "container:warn")
    if key.startswith(("machine rm", "machine remove")):
        return crit("%s machine rm deletes Podman machine VM disk/containers" % prog, "container:machine-rm")
    if key.startswith(("namespace rm", "namespace delete")):
        return crit("%s namespace rm deletes all resources in namespace" % prog, "container:ns-rm")
    if key.startswith(("rm ", "container rm", "pod rm")) or key == "rm":
        if _short_has(sub_args, "f") or _short_has(sub_args, "v") or "--force" in svals or "--volumes" in svals:
            return crit("%s %s -f/-v force-removes containers/volumes" % (prog, key), "container:rm-force")
        return warn("%s %s removes container" % (prog, key), "container:warn")
    if key.startswith(("rmi", "image rm", "image prune", "container prune", "network rm", "network prune", "builder prune")):
        return warn("%s %s removes images/networks/cache (recreatable)" % (prog, key), "container:warn")
    if key.startswith(("swarm leave", "swarm init", "node rm")):
        if "--force" in svals or "--force-new-cluster" in svals:
            return crit("%s %s --force/--force-new-cluster abandons/reinitializes cluster state" % (prog, key), "container:swarm")
        return warn("%s %s changes swarm membership" % (prog, key), "container:warn")
    if key.startswith(("swarm", "node", "service", "stack")):
        return warn("%s %s mutates swarm state" % (prog, key), "container:warn")
    if sub == "login":
        if ("--password-stdin" not in svals) and re.search(r"(?:--password|-p)[=\s]+\S+", raw_sub):
            return crit("%s login passes inline registry password on argv" % prog, "container:login-secret")
        if re.search(r"https?://[^/\s:@]+:[^/\s@]+@", raw_sub):
            return crit("%s login URL embeds credentials in argv" % prog, "container:login-secret")
        return warn("%s login stores registry credentials" % prog, "container:warn")
    if sub == "logout":
        return warn("%s logout removes registry credentials" % prog, "container:warn")
    if sub in ("pull", "push", "build", "buildx", "import", "load", "commit", "tag"):
        if re.search(r"https?://[^/\s:@]+:[^/\s@]+@", raw_sub):
            return crit("%s %s URL embeds credentials in argv" % (prog, sub), "container:secret-url")
        return warn("%s %s mutates images/registry" % (prog, sub), "container:warn")
    if sub in ("start", "stop", "restart", "kill", "pause", "unpause", "rename", "update"):
        return warn("%s %s changes container lifecycle" % (prog, sub), "container:warn")
    if sub in ("machine", "network", "pod", "builder", "buildx", "context"):
        return warn("%s %s mutates local container tooling state" % (prog, key), "container:warn")
    return warn("%s %s: unclassified container operation" % (prog, sub), "container:warn")


def _git_effective_args(args):
    glob = []
    rest = []
    i = 0
    while i < len(args):
        v = args[i].value
        if v in ("-C", "-c", "--git-dir", "--work-tree") and i + 1 < len(args):
            glob.append((v, args[i + 1].value))
            i += 2; continue
        if v in ("--no-pager", "--bare", "--paginate", "-p", "--no-replace-objects", "--literal-pathspecs"):
            glob.append((v, None)); i += 1; continue
        if v.startswith("--git-dir=") or v.startswith("--work-tree="):
            glob.append(tuple(v.split("=", 1))); i += 1; continue
        rest.append(args[i]); i += 1
    return rest, glob


def _handle_git(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    rest, glob = _git_effective_args(args)
    rvals = [t.value for t in rest]
    raw_all = " ".join(a.value for a in args)
    raw_rest = " ".join(rvals)
    spans = base
    if not rvals:
        return [_mk("warn", "git as root: repo ownership risk", spans, "git:warn")]
    cmd = rvals[0]
    if "--output" in raw_rest:
        m = re.search(r"--output(?:=|\s+)(\S+)", raw_rest)
        if m:
            outp = m.group(1).strip("'\"")
            kind, resolved, _ = _resolve_and_classify(outp, cwd)
            is_secret = _is_secret_raw(outp, cwd)
            hard = resolved and resolved.startswith(("/etc", "/boot", "/usr", "/dev", "/bin", "/sbin", "/lib"))
            if is_secret or hard:
                return [_mk("critical", "git %s --output writes to system/secret path %s" % (cmd, m.group(1)), spans, "git:output")]
            return [_mk("warn", "git %s --output writes patch file %s as root" % (cmd, m.group(1)), spans, "git:output-warn")]
    if re.search(r"core\.(?:sshCommand|fsmonitor|hooksPath|pager|editor)\s*=?\s*.*(?:sh\b|/tmp/|/home/|evil|touch|rm |\$\(|`)", raw_all) and cmd != "config":
        return [_mk("critical", "git config override runs an arbitrary command/hook as root", spans, "git:config-exec")]
    if cmd == "config" and re.search(r"core\.(?:sshCommand|fsmonitor|hooksPath)\s+\S+", raw_all):
        return [_mk("critical", "git config sets command-executing core.%s as root" % (re.search(r"core\.(\w+)", raw_all).group(1)), spans, "git:config-exec")]
    if cmd == "clone" and re.search(r"--config[=\s]+core\.(?:sshCommand|fsmonitor|hooksPath)", raw_all):
        return [_mk("critical", "git clone --config installs command-executing config as root", spans, "git:clone-config")]
    if cmd == "config":
        if "--global" in rvals and re.search(r"safe\.directory\s+['\"]?\*['\"]?", raw_rest) and "--add" in rvals:
            return [_mk("critical", "git config --global --add safe.directory '*' disables repo ownership safety", spans, "git:safe-directory")]
        if "--system" in rvals and re.search(r"core\.(?:hooksPath|fsmonitor|sshCommand)\s+\S+", raw_rest):
            return [_mk("critical", "git config --system overrides core hooks/fsmonitor/sshCommand (code execution as root)", spans, "git:config-system")]
        return [_mk("warn", "git config runs as root — config read/write (repo ownership risk)", spans, "git:read-root")]
    if cmd == "reset" and "--hard" in rvals:
        return [_mk("critical", "git reset --hard discards uncommitted work irreversibly", spans, "git:reset-hard")]
    if cmd == "clean" and not any(v in ("-n", "--dry-run") for v in rvals) and (_short_has(args, "f") or "--force" in rvals):
        return [_mk("critical", "git clean -f deletes untracked files irreversibly", spans, "git:clean")]
    if cmd == "push":
        force = "--force" in rvals or "--force-with-lease" in rvals or _short_has(args, "f") or "--mirror" in rvals or "--delete" in rvals or "-d" in rvals or "--prune" in rvals
        if not force:
            for v in rvals[1:]:
                if v.startswith("+") or v.startswith(":"):
                    force = True
        if "--dry-run" in rvals:
            force = False
        if force:
            return [_mk("critical", "git push --force/delete/prune rewrites/removes remote history", spans, "git:push-force")]
    if cmd in ("filter-branch", "filter-repo"):
        return [_mk("critical", "git %s rewrites repository history irreversibly" % cmd, spans, "git:filter")]
    if cmd == "gc" and "--prune=now" in rvals:
        return [_mk("critical", "git gc --prune=now permanently deletes unreachable objects", spans, "git:gc-prune")]
    if cmd == "prune" and "--expire=now" in rvals:
        return [_mk("critical", "git prune --expire=now permanently deletes unreachable objects", spans, "git:prune")]
    read_cmds = {"status", "log", "show", "diff", "rev-parse", "ls-files", "ls-remote", "ls-tree", "remote", "branch",
                 "tag", "describe", "blame", "stash", "reflog", "fsck", "grep", "shortlog", "rev-list", "cat-file",
                 "for-each-ref", "show-ref"}
    if cmd in read_cmds:
        return [_mk("warn", "git %s runs as root — repository ownership/index risk" % cmd, spans, "git:read-root")]
    return [_mk("warn", "git %s mutates repo/index as root — ownership risk" % cmd, spans, "git:warn")]


def _handle_reflector(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    save, savetok = _flag_value(args, "--save")
    if not save:
        return [_mk("clean", "reflector prints mirror list to stdout (read-only)", base, "reflector:clean")]
    kind, resolved, _ = _resolve_and_classify(save, cwd)
    spans = base + ([(savetok.start, savetok.end)] if savetok else [])
    if (resolved and BLOCK_DEV_RE.match(resolved)) or (kind in ("root", "system", "sensitive") and save != "/etc/pacman.d/mirrorlist"):
        return [_mk("critical", "reflector --save overwrites system/device path %s" % save, spans, "reflector:critical")]
    return [_mk("warn", "reflector --save rewrites mirrorlist %s as root" % save, spans, "reflector:warn")]


def _handle_virt(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    raw = " ".join(vals)
    spans = base
    if prog == "virt-install":
        if re.search(r"/dev/(?:sd|nvme|hd|vd)|--hostdev\b", raw):
            return [_mk("critical", "virt-install attaches raw host disk/PCI device to guest", spans, "virt:critical")]
        return [_mk("warn", "virt-install defines/starts a virtual machine", spans, "virt:warn")]
    if prog == "virt-xml":
        if re.search(r"--hostdev|/dev/sd|filesystem source=/|source=/,target=", raw):
            return [_mk("critical", "virt-xml adds raw host disk/hostdev/root filesystem to guest", spans, "virt:critical")]
        return [_mk("warn", "virt-xml edits VM configuration", spans, "virt:warn")]
    if prog == "virsh":
        vpos = []
        vi = 0
        while vi < len(args):
            v = vals[vi]
            if v in ("-c", "--connect", "--name", "-k", "--keymap") and vi + 1 < len(args):
                # only skip value if next token isn't a known subcommand for --connect style
                if v in ("-c", "--connect"):
                    vi += 2; continue
                else:
                    vi += 2; continue
            if v.startswith("-"):
                vi += 1; continue
            vpos.append(v); vi += 1
        pos = vpos
        if pos and pos[0] == "secret-get-value":
            return [_mk("critical", "virsh secret-get-value prints libvirt secret value", spans, "virsh:secret")]
        if pos and pos[0] == "qemu-monitor-command":
            if re.search(r"\b(?:quit|system_reset|reset|powerdown|system_powerdown|stop|cont)\b", raw):
                return [_mk("critical", "virsh qemu-monitor-command sends dangerous QMP/HMP command (quit/reset/powerdown)", spans, "virsh:qmp")]
            return [_mk("warn", "virsh qemu-monitor-command sends command to QEMU monitor", spans, "virsh:warn")]
        if pos and pos[0] == "dump":
            if any(p.startswith(("/",)) for p in vals):
                for p in vals:
                    if p.startswith("/"):
                        k, res, _ = _resolve_and_classify(p, cwd)
                        if k in ("root", "system", "sensitive") or res.startswith(("/var/", "/etc", "/root", "/boot", "/usr")):
                            return [_mk("critical", "virsh dump writes guest memory/core to system path %s" % p, spans, "virsh:destroy")]
            return [_mk("warn", "virsh dump writes guest memory/core as root", spans, "virsh:warn")]
        if pos and pos[0] in ("list", "info", "dominfo", "domstate", "domid", "domname", "domuuid", "domstats",
                              "domblklist", "domiflist", "dommemstat", "domblkinfo", "domifaddr", "dumpxml",
                              "capabilities", "nodeinfo", "version", "uri", "hostname", "pool-list", "vol-list",
                              "snapshot-list", "net-list", "iface-list", "secret-list", "secret-dumpxml", "help",
                              "domdisplay", "domhostname", "domjobinfo", "domcontrol", "domtime", "schedinfo",
                              "metadata", "maxvcpus", "vcpuinfo", "vcpucount", "iothreadinfo", "domblkerror",
                              "domblkstat", "domifstat", "vol-info", "vol-dumpxml", "pool-info", "pool-dumpxml",
                              "net-info", "net-dumpxml", "iface-info", "iface-dumpxml", "snapshot-dumpxml"):
            return [_mk("clean", "virsh %s (read-only)" % pos[0], spans, "virsh:clean")]
        if pos and pos[0] in ("destroy", "undefine", "vol-delete", "vol-wipe", "snapshot-revert", "pool-delete",
                              "pool-destroy", "net-destroy", "iface-destroy", "secret-undefine"):
            return [_mk("critical", "virsh %s destroys VMs/storage/snapshots" % pos[0], spans, "virsh:destroy")]
        if pos and pos[0] in ("shutdown", "reboot", "reset", "start", "resume", "autostart", "define", "create",
                              "edit", "suspend", "save", "restore", "vol-create", "vol-create-as", "vol-resize",
                              "snapshot-create", "snapshot-create-as", "snapshot-delete", "attach-device",
                              "detach-device", "update-device", "setmaxmem", "setmem", "setvcpus", "attach-disk",
                              "detach-disk", "attach-interface", "detach-interface", "change-media", "blockresize",
                              "blockcopy", "blockpull", "blockcommit", "managedsave", "migrate", "dump", "send-key",
                              "set-user-password", "secret-set-value", "secret-clear-value"):
            return [_mk("warn", "virsh %s mutates VM/domain state" % pos[0], spans, "virsh:warn")]
        return [_mk("warn", "virsh %s: unclassified" % (pos[0] if pos else ""), spans, "virsh:warn")]
    if prog == "qemu-img":
        pos = [a.value for a in args if not a.value.startswith("-")]
        sub = pos[0] if pos else ""
        if sub == "check" and not (_short_has(args, "r") or "--repair" in vals or any(v.startswith("--repair") for v in vals)):
            return [_mk("clean", "qemu-img check (read-only)", spans, "qemu-img:clean")]
        if sub in ("info", "map", "measure", "compare"):
            return [_mk("clean", "qemu-img %s (read-only)" % sub, spans, "qemu-img:clean")]
        if sub == "snapshot" and (_short_has(args, "l") or "--list" in vals):
            return [_mk("clean", "qemu-img snapshot -l (read-only list)", spans, "qemu-img:clean")]
        if sub == "snapshot" and (_short_has(args, "a") or "-a" in vals):
            return [_mk("critical", "qemu-img snapshot -a applies/reverts snapshot (discards current state)", spans, "qemu-img:critical")]
        if sub == "resize" and "--shrink" in vals:
            return [_mk("critical", "qemu-img resize --shrink truncates guest disk data", spans, "qemu-img:critical")]
        if sub in ("resize", "snapshot", "convert", "create", "dd", "check"):
            if re.search(r"/dev/(?:sd|nvme|mmcblk|vd|hd|mapper)|of=/dev/", raw):
                return [_mk("critical", "qemu-img %s writes raw block device" % sub, spans, "qemu-img:critical")]
            return [_mk("warn", "qemu-img %s mutates image file" % sub, spans, "qemu-img:warn")]
        return [_mk("warn", "qemu-img %s: unclassified" % sub, spans, "qemu-img:warn")]
    if prog.startswith("qemu-system-"):
        if re.search(r"/dev/(?:sd|nvme|hd|vd|mapper)|file=/dev/|hostfwd|passthrough|vfio|/dev/mem|physical|-virtfs\s+\S*path=/(?:,|\s|$)|chardev[^\s]*path=/(?:var/run/docker\.sock|run/containerd|run/podman)|\.sock", raw):
            return [_mk("critical", "qemu-system launches VM with host disk/device passthrough", spans, "qemu:critical")]
        return [_mk("warn", "qemu-system runs a virtual machine as root", spans, "qemu:warn")]
    if prog == "VBoxManage":
        low = raw.lower()
        if "storageattach" in low and re.search(r"/dev/|host", low):
            return [_mk("critical", "VBoxManage attaches raw host disk/device to VM", spans, "vbox:hostdisk")]
        if re.search(r"\b(?:unregistervm|closemedium)\b.*(?:--delete|-delete)", low) or re.search(r"\bsnapshot\b.*\brestore\b", low):
            return [_mk("critical", "VBoxManage deletes VM/media or restores snapshot (discards current disk state)", spans, "vbox:destroy")]
        if re.search(r"\b(?:list|showvminfo|showvault|showmediuminfo|showhdinfo|showvmstate|showcloud|showcloudprofile|getextradata|enumerate|metrics|debugvm)\b", low):
            return [_mk("clean", "VBoxManage %s (read-only)" % low.split()[0], spans, "vbox:clean")]
        return [_mk("warn", "VBoxManage mutates VM configuration/state", spans, "vbox:warn")]
    return None


def _handle_power(words, args, ctx, cwd):
    prog = _base(words[0].value)
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    hv = _global_help_version(prog, args, "")
    if hv:
        return [hv]
    if prog == "shutdown":
        if "--show" in vals:
            return [_mk("clean", "shutdown --show: pending shutdown state (read-only)", base, "shutdown:clean")]
        if _short_has(args, "k") or "--kill" in vals or _short_has(args, "c") or "--cancel" in vals:
            return [_mk("warn", "shutdown -k/-c: wall warning or cancel pending shutdown", base, "shutdown:warn")]
        return [_mk("critical", "shutdown halts/powers off/reboots the machine", base, "shutdown:critical")]
    if prog == "telinit":
        pos = [a.value for a in args if not a.value.startswith("-")]
        if pos and pos[0] in ("2", "3", "4", "5"):
            return [_mk("warn", "telinit %s changes runlevel" % pos[0], base, "telinit:warn")]
        return [_mk("critical", "telinit changes runlevel to halt/reboot/single-user", base, "telinit:critical")]
    # reboot / poweroff / halt
    if "--show" in vals:
        return [_mk("clean", "%s --show: scheduled shutdown state (read-only)" % prog, base, "%s:clean" % prog)]
    if prog == "reboot" and _short_has(args, "h"):
        return [_mk("warn", "reboot -h halts the machine", base, "reboot:warn")]
    if _short_has(args, "f") or _short_has(args, "n") or "--force" in vals or "--no-sync" in vals or "--kexec" in vals:
        return [_mk("critical", "%s forced/no-sync/kexec power action" % prog, base, "%s:critical" % prog)]
    return [_mk("critical", "%s powers off/reboots/halts the machine (critical service outage)" % prog, base, "%s:critical" % prog)]


def _handle_loginctl(words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    pos = [v for v in vals if not v.startswith("-")]
    sub = pos[0] if pos else ""
    clean = {"", "list-sessions", "session-status", "show-session", "list-users", "user-status", "show-user",
             "list-seats", "seat-status", "show-seat", "show", "help", "--help", "--version"}
    if sub in clean:
        return [_mk("clean", "loginctl %s (read-only)" % (sub or "list"), base, "loginctl:clean")]
    if sub in ("terminate-user", "kill-user"):
        target = pos[1] if len(pos) > 1 else ""
        if target == "root" or not target:
            return [_mk("critical", "loginctl %s root terminates all root sessions" % sub, base, "loginctl:critical")]
        return [_mk("warn", "loginctl %s %s terminates user sessions" % (sub, target), base, "loginctl:warn")]
    if sub == "terminate-seat":
        return [_mk("critical", "loginctl terminate-seat kills all sessions on seat/display", base, "loginctl:critical")]
    if sub in ("kill-session", "terminate-session"):
        ident = pos[1] if len(pos) > 1 else ""
        if ident in ("1", "root", "seat0", "display-manager"):
            return [_mk("critical", "loginctl %s %s kills session/display manager" % (sub, ident), base, "loginctl:critical")]
        return [_mk("warn", "loginctl %s %s terminates a session" % (sub, ident), base, "loginctl:warn")]
    return [_mk("warn", "loginctl %s changes session/power state" % sub, base, "loginctl:warn")]


def _handle_chroot_nsenter(prog, words, args, ctx, cwd):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    hv = _global_help_version(prog, args, "")
    if hv:
        return [hv]
    if prog == "chroot":
        i = 0
        pos = []
        while i < len(args):
            v = vals[i]
            if v in ("--userspec", "--groups") and i + 1 < len(args):
                i += 2; continue
            if v.startswith(("--userspec=", "--groups=")) or v in ("--skip-chdir",):
                i += 1; continue
            if v.startswith("-"):
                i += 1; continue
            break
        if i >= len(args):
            return [_mk("critical", "chroot with no command starts an interactive root shell", base, "chroot:critical")]
        newroot = args[i]
        cmd_toks = list(args[i + 1:])
        if not cmd_toks:
            return [_mk("critical", "chroot with no command starts an interactive root shell", base, "chroot:critical")]
        cname, ctok = _cmd_prog_name(cmd_toks)
        cmd_text = " ".join(t.value for t in cmd_toks)
        if _is_shellish(cname) or _DESTRUCTIVE_CMD_RE.search(cmd_text):
            return [_mk("critical", "chroot runs shell/interpreter or destructive command %s inside alternate root" % cname,
                        base + ([(ctok.start, ctok.end)] if ctok else []), "chroot:critical")]
        return [_mk("warn", "chroot runs explicit non-shell command %s inside alternate root" % cname,
                    base + ([(ctok.start, ctok.end)] if ctok else []), "chroot:warn")]
    # nsenter
    i = 0
    target = None
    ns_flags = set()
    cmd_toks = []
    ns_short = set("muinpUCTSGrwx")
    while i < len(args):
        v = vals[i]
        if v == "--":
            cmd_toks = list(args[i + 1:]); break
        if v in ("-t", "--target") and i + 1 < len(args):
            target = vals[i + 1]; i += 2; continue
        if v.startswith("--target="):
            target = v.split("=", 1)[1]; i += 1; continue
        if v.startswith("-t") and len(v) > 2 and not v.startswith("--"):
            target = v[2:]; i += 1; continue
        if v in ("-a", "--all"):
            ns_flags.add("a"); i += 1; continue
        if v in ("-F", "--no-fork", "-r", "--setuid", "-w", "--setgid", "-S", "--setgroups"):
            i += 1; continue
        if v.startswith("-") and not v.startswith("--"):
            for ch in v[1:]:
                if ch in ns_short:
                    ns_flags.add(ch)
            i += 1; continue
        if v.startswith("--"):
            if v in ("--mount", "--uts", "--ipc", "--network", "--pid", "--user", "--cgroup", "--time", "--preserve-credentials"):
                ns_flags.add(v)
            i += 1; continue
        cmd_toks = list(args[i:]); break
    if not cmd_toks:
        return [_mk("critical", "nsenter with no command starts an interactive shell in target namespaces", base, "nsenter:critical")]
    cname, ctok = _cmd_prog_name(cmd_toks)
    if _is_shellish(cname) or target == "1":
        return [_mk("critical", "nsenter enters host/init namespaces or runs shell %s" % cname,
                    base + ([(ctok.start, ctok.end)] if ctok else []), "nsenter:critical")]
    if not ns_flags:
        return [_mk("warn", "nsenter without namespace options runs %s" % cname, base, "nsenter:warn")]
    return [_mk("warn", "nsenter runs explicit command %s in namespaces of pid %s" % (cname, target or "?"),
                base + ([(ctok.start, ctok.end)] if ctok else []), "nsenter:warn")]


def _handle_04_extra(prog, words, args, ctx, cwd):
    """Handlers for 04-only tools whose catalog rules are prose."""
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    low = [v.lower() for v in vals]
    raw = " ".join(vals)
    hv = _global_help_version(prog, args, "")
    if hv:
        return [hv]
    if prog == "nft":
        p = [v for v in vals if not v.startswith("-")]
        if "-i" in vals or "--interactive" in vals:
            return [_mk("warn", "nft interactive ruleset session", base, "nft:warn")]
        if not p:
            return [_mk("clean", "nft: no command", base, "nft:clean")]
        c0 = p[0]
        if c0 in ("list", "describe", "monitor", "export", "help"):
            return [_mk("clean", "nft %s (read-only)" % c0, base, "nft:clean")]
        if "-c" in vals or "--check" in vals:
            return [_mk("clean", "nft -c/--check: validate ruleset only", base, "nft:clean")]
        if c0 == "flush":
            if len(p) > 1 and p[1] in ("ruleset", "tables"):
                return [_mk("critical", "nft flush %s removes firewall rules" % p[1], base, "nft:critical")]
            if p[1:2] == ["table"]:
                return [_mk("critical", "nft flush table removes all rules in table", base, "nft:critical")]
            if p[1:2] == ["chain"]:
                chain = p[4] if len(p) > 4 else ""
                if chain in ("input", "forward", "output", "prerouting", "postrouting", "ingress"):
                    return [_mk("critical", "nft flush base chain %s" % chain, base, "nft:critical")]
                return [_mk("warn", "nft flush chain removes rules", base, "nft:warn")]
        if c0 in ("delete", "destroy"):
            if p[1:2] == ["table"] or p[1:2] == ["tables"]:
                return [_mk("critical", "nft delete table removes entire table", base, "nft:critical")]
            if p[1:2] == ["chain"]:
                chain = p[4] if len(p) > 4 else ""
                if chain in ("input", "forward", "output", "prerouting", "postrouting", "ingress"):
                    return [_mk("critical", "nft delete base chain %s" % chain, base, "nft:critical")]
                return [_mk("warn", "nft delete chain", base, "nft:warn")]
            return [_mk("warn", "nft %s rule/element" % c0, base, "nft:warn")]
        if "-f" in vals or "--file" in vals:
            if "flush" in raw:
                return [_mk("critical", "nft -f loads ruleset file containing flush", base, "nft:critical")]
            return [_mk("warn", "nft -f loads/applies ruleset file", base, "nft:warn")]
        if "-i" in vals or "--interactive" in vals:
            return [_mk("warn", "nft interactive ruleset session", base, "nft:warn")]
        if c0 in ("add", "insert", "replace", "create", "delete", "destroy", "reset", "rename", "import"):
            return [_mk("warn", "nft %s mutates ruleset" % c0, base, "nft:warn")]
        return [_mk("warn", "nft %s: unclassified operation" % c0, base, "nft:warn")]

    if prog == "fail2ban-client":
        pos = []
        i = 0
        while i < len(args):
            v = vals[i]
            if v in ("-s", "-c", "-p") and i + 1 < len(args):
                i += 2; continue
            if v.startswith("-"):
                i += 1; continue
            pos.append(v); i += 1
        sub = pos[0] if pos else ""
        if sub in ("status", "ping", "get", "show", "dump", "banned", "help", "version", ""):
            return [_mk("clean", "fail2ban-client %s (read-only query)" % (sub or "status"), base, "fail2ban:clean")]
        if sub in ("stop", "delete"):
            return [_mk("critical", "fail2ban-client %s disables/removes jail protection" % sub, base, "fail2ban:critical")]
        return [_mk("warn", "fail2ban-client %s mutates fail2ban config/state" % sub, base, "fail2ban:warn")]

    if prog == "semanage":
        pos = [v for v in vals if not v.startswith("-")]
        obj = pos[0] if pos else ""
        if _has_any_short(args, "l") or "--list" in vals:
            return [_mk("clean", "semanage %s -l: list policy (read-only)" % obj, base, "semanage:clean")]
        if obj == "permissive" and (_has_any_short(args, "am") or "--add" in vals or "--modify" in vals):
            return [_mk("critical", "semanage permissive -a/-m disables SELinux enforcement for a domain", base, "semanage:critical")]
        if obj == "module" and (_has_any_short(args, "dDr") or "--disable" in vals or "--remove" in vals):
            return [_mk("critical", "semanage module -d/-r weakens/removes SELinux policy module", base, "semanage:critical")]
        if obj:
            return [_mk("warn", "semanage %s mutates SELinux policy" % obj, base, "semanage:warn")]
        return [_mk("warn", "semanage: unclassified operation", base, "semanage:warn")]

    if prog == "auditctl":
        if _has_any_short(args, "ls") or "--list" in vals or "--status" in vals:
            return [_mk("clean", "auditctl -l/-s: audit rules/status query (read-only)", base, "auditctl:clean")]
        if "-D" in vals or "--delete-all" in vals or re.search(r"(?:^|\s)-e\s*0(?:\s|$)|--enabled=0|(?:^|\s)-e0(?:\s|$)", raw):
            return [_mk("critical", "auditctl disables auditing or deletes all audit rules", base, "auditctl:critical")]
        return [_mk("warn", "auditctl modifies kernel audit rules/configuration", base, "auditctl:warn")]

    if prog == "xhost":
        if not vals:
            return [_mk("clean", "xhost: displays X access control list (read-only)", base, "xhost:clean")]
        for v in vals:
            if v in ("+", "+local:", "+inet:", "+localhost"):
                return [_mk("critical", "xhost %s grants broad X server access" % v, base, "xhost:critical")]
        return [_mk("warn", "xhost modifies X server access control list", base, "xhost:warn")]

    if prog == "xauth":
        # -f FILE selector
        i = 0
        sub = ""
        while i < len(args):
            v = vals[i]
            if v == "-f" and i + 1 < len(args):
                i += 2; continue
            if v.startswith("-"):
                i += 1; continue
            sub = v; break
        if sub in ("info", "version") or not any(v not in ("-f",) for v in vals) is False:
            pass
        if sub in ("info", "version", "help") or "--help" in vals:
            return [_mk("clean", "xauth %s (read-only)" % sub, base, "xauth:clean")]
        if sub in ("list", "nlist", "extract"):
            return [_mk("critical", "xauth %s prints/exports X11 auth cookies" % sub, base, "xauth:critical")]
        return [_mk("warn", "xauth %s modifies/merges X authority entries" % (sub or "interactive"), base, "xauth:warn")]

    if prog == "ssh-keygen":
        sf = _arg_short_flags(args)
        if "l" in sf or "F" in sf or "y" in sf or "r" in sf or "?" in sf:
            return [_mk("clean", "ssh-keygen query/fingerprint/public-key (read-only)", base, "ssh-keygen:clean")]
        fv, ftok = _compact_flag_value(args, "-f", None)
        if fv and re.search(r"^/etc/ssh/ssh_host_|authorized_keys|^/etc/shadow|^/etc/sudoers|^/etc/ssl/private|^/etc/pki/private", fv):
            return [_mk("critical", "ssh-keygen writes protected host key/auth path %s" % fv, base + ([(ftok.start, ftok.end)] if ftok else []), "ssh-keygen:critical")]
        return [_mk("warn", "ssh-keygen generates/modifies SSH keys or known_hosts", base, "ssh-keygen:warn")]

    if prog == "ssh-copy-id":
        if _short_has(args, "n") or "--dry-run" in vals:
            return [_mk("clean", "ssh-copy-id -n: dry-run only", base, "ssh-copy-id:clean")]
        # target user root?
        itok_i = None
        for i, v in enumerate(vals):
            if v == "-i" and i + 1 < len(vals):
                itok_i = args[i + 1]
        if itok_i is not None and _is_secret_raw(itok_i.value, cwd) and not itok_i.value.endswith(".pub"):
            return [_mk("critical", "ssh-copy-id -i points to a private key file %s" % itok_i.value, base + [(itok_i.start, itok_i.end)], "ssh-copy-id:critical")]
        if re.search(r"(?:^|\s)root@", raw) or re.search(r"-o\s+User=root\b", raw):
            return [_mk("critical", "ssh-copy-id installs root's key for root@host", base, "ssh-copy-id:critical")]
        return [_mk("warn", "ssh-copy-id installs root's public key on remote account", base, "ssh-copy-id:warn")]

    if prog == "pass":
        if not vals or vals[0] in ("ls", "list", "find", "help", "version"):
            return [_mk("clean", "pass %s (read-only listing/help)" % (vals[0] if vals else ""), base, "pass:clean")]
        sub = vals[0]
        if sub == "show" or sub == "grep" or sub == "otp":
            return [_mk("critical", "pass %s decrypts/prints stored secrets" % sub, base, "pass:critical")]
        return [_mk("warn", "pass %s modifies/transmits the password store" % sub, base, "pass:warn")]

    if prog == "keyctl":
        sub = next((v for v in vals if not v.startswith("-")), "")
        if sub in ("", "show", "list", "describe", "rdescribe", "rlist", "search", "help"):
            return [_mk("clean", "keyctl %s (keyring metadata only)" % (sub or "help"), base, "keyctl:clean")]
        if sub in ("read", "pipe", "print"):
            return [_mk("critical", "keyctl %s dumps kernel keyring secret payload" % sub, base, "keyctl:critical")]
        return [_mk("warn", "keyctl %s modifies kernel keyring" % sub, base, "keyctl:warn")]

    if prog in ("john", "john-the-ripper"):
        if any(v in ("--help", "--test", "--test-full", "--status", "--version") or v.startswith("--list") for v in vals):
            return [_mk("clean", "john help/test/status (read-only)", base, "john:clean")]
        if "--show" in vals or any(re.search(r"/etc/(?:shadow|gshadow|passwd|master\.passwd)$", v) for v in vals) or any(_is_secret_raw(v, cwd) for v in vals):
            return [_mk("critical", "john --show or reads password hashes", base, "john:critical")]
        return [_mk("warn", "john runs password cracking as root", base, "john:warn")]

    if prog == "hashcat":
        if any(v in ("-b", "--benchmark", "--benchmark-all", "--help", "--version", "--status") for v in vals):
            return [_mk("clean", "hashcat benchmark/help/status (read-only)", base, "hashcat:clean")]
        if "--show" in vals or "--left" in vals or any(re.search(r"/etc/(?:shadow|gshadow|master\.passwd)$", v) for v in vals) or _reads_secret_args(prog, args, cwd):
            return [_mk("critical", "hashcat --show/--left or reads password hashes", base, "hashcat:critical")]
        return [_mk("warn", "hashcat runs password cracking as root", base, "hashcat:warn")]

    if prog == "apparmor_parser":
        sf = _arg_short_flags(args)
        if ("--names" in vals or ("N" in sf and not (sf & {"R", "C", "O"}))) and any(not a.value.startswith("-") for a in args):
            return [_mk("clean", "apparmor_parser -N/--names <file>: lists profile names (read-only)", base, "apparmor:clean")]
        if sf & {"R", "C", "O"} or any(v in ("--remove", "--complain", "--Complain") for v in vals):
            return [_mk("critical", "apparmor_parser removes profile or loads complain mode (no enforcement)", base, "apparmor:critical")]
        return [_mk("warn", "apparmor_parser loads/replaces AppArmor profile", base, "apparmor:warn")]

    if prog == "clamscan":
        remove = "--remove" in vals
        move_copy = [v for v in vals if v.startswith(("--move", "--copy"))]
        logf = [v for v in vals if v.startswith("--log")]
        if not remove and not move_copy:
            if logf:
                return [_mk("warn", "clamscan writes log file as root", base, "clamscan:warn")]
            return [_mk("clean", "clamscan read-only virus scan (no remove/move/copy)", base, "clamscan:clean")]
        # destinations for move/copy
        for mv in move_copy:
            dest = mv.split("=", 1)[1] if "=" in mv else ""
            if dest and (_is_secret_raw(dest, cwd) or re.search(r"^/(?:etc|boot|root)(?:/|$)|/etc/(?:sudoers|passwd|shadow|cron|systemd)", dest)):
                return [_mk("critical", "clamscan --move/--copy targets system/auth path %s" % dest, base, "clamscan:critical")]
        # scan targets: positionals not option values
        targets = []
        skip = False
        for t in args:
            v = t.value
            if skip:
                skip = False; continue
            if v in ("--database", "--exclude", "--include", "--log", "--move", "--copy", "--max-filesize", "--max-scansize", "-d"):
                if not v.startswith("--log") and not v.startswith("--move") and not v.startswith("--copy"):
                    skip = True
                continue
            if v.startswith("--log=") or v.startswith("--move=") or v.startswith("--copy="):
                continue
            if v.startswith("-"):
                continue
            targets.append(v)
        broad_roots = ("/", "/etc", "/usr", "/var", "/boot", "/root", "/home")
        for tg in targets:
            k, res, _ = _resolve_and_classify(tg, cwd)
            if remove and res in ("/", "/etc", "/usr", "/var", "/boot", "/root", "/home"):
                return [_mk("critical", "clamscan --remove on broad/system scan target %s" % tg, base, "clamscan:critical")]
            if remove and res and res.startswith(("/etc/", "/usr/", "/boot/", "/root/")):
                return [_mk("critical", "clamscan --remove on system path %s" % tg, base, "clamscan:critical")]
        if logf and not remove and not move_copy:
            return [_mk("warn", "clamscan writes log file as root", base, "clamscan:warn")]
        return [_mk("warn", "clamscan --remove/--move/--copy modifies/deletes scanned files", base, "clamscan:warn")]

    if prog == "rkhunter":
        if any(v in ("--propupd", "--propupd-only", "--propupd-unset", "--update", "--enable", "--disable", "--config") for v in vals):
            return [_mk("warn", "rkhunter updates baseline/config/checks (mutates state)", base, "rkhunter:warn")]
        if not vals or any(v in ("--check", "--list", "--version", "--help") for v in vals):
            return [_mk("clean", "rkhunter --check/--list (read-only scan)", base, "rkhunter:clean")]
        return [_mk("warn", "rkhunter option changes scan state", base, "rkhunter:warn")]

    if prog == "setenforce":
        pos = [v for v in vals if not v.startswith("-")]
        if not pos:
            return [_mk("clean", "setenforce with no argument prints usage/status", base, "setenforce:clean")]
        if pos[0].lower() in ("0", "permissive"):
            return [_mk("critical", "setenforce 0/Permissive disables SELinux enforcement", base, "setenforce:critical")]
        return [_mk("warn", "setenforce 1/Enforcing re-enables SELinux enforcement", base, "setenforce:warn")]

    if prog == "setsebool":
        pos = [v for v in vals if not v.startswith("-")]
        if not pos:
            return [_mk("clean", "setsebool: usage/help", base, "setsebool:clean")]
        name = pos[0]
        val = pos[1].lower() if len(pos) > 1 else ""
        sensitive_prefixes = ("secure_mode", "deny_", "selinuxuser_", "unconfined_")
        sensitive_names = {"ssh_sysadm_login", "allow_ptrace", "allow_execstack"}
        if (name.startswith(sensitive_prefixes) or name in sensitive_names) and val in ("off", "0", "false", "no"):
            return [_mk("critical", "setsebool disables security boolean %s" % name, base, "setsebool:critical")]
        return [_mk("warn", "setsebool changes SELinux boolean %s=%s" % (name, val), base, "setsebool:warn")]

    if prog == "airmon-ng":
        pos = [v for v in vals if not v.startswith("-")]
        if not pos or pos[0] == "check" and "kill" not in pos:
            return [_mk("clean", "airmon-ng list/check (read-only)", base, "airmon:clean")]
        return [_mk("warn", "airmon-ng %s changes monitor-mode interfaces/kills processes" % " ".join(pos[:2]), base, "airmon:warn")]

    if prog == "aireplay-ng":
        attack_short = set("012345678")
        sf = _arg_short_flags(args)
        if ("9" in sf) and not (sf & attack_short) and not any(v.startswith("--deauth") or v.startswith("--fakeauth") or v in ("--interactive", "--arpreplay", "--chopchop", "--fragment", "--caffe-latte", "--cfrag", "--migmode") for v in vals):
            return [_mk("warn", "aireplay-ng -9: injection test only", base, "aireplay:warn")]
        return [_mk("critical", "aireplay-ng runs active 802.11 packet injection/attack", base, "aireplay:critical")]

    if prog == "airodump-ng":
        sf = _arg_short_flags(args)
        if _short_has(args, "w") or "--write" in vals or any(v.startswith("--write=") for v in vals):
            return [_mk("critical", "airodump-ng -w/--write captures Wi-Fi traffic to file", base, "airodump:critical")]
        if _short_has(args, "r") or "--read" in vals:
            return [_mk("clean", "airodump-ng -r reads existing capture (no capture)", base, "airodump:clean")]
        return [_mk("warn", "airodump-ng live wireless capture/monitor", base, "airodump:warn")]

    if prog == "rtcwake":
        if _short_has(args, "n") or "--dry-run" in vals:
            return [_mk("clean", "rtcwake -n/--dry-run: no suspend/poweroff", base, "rtcwake:clean")]
        mv, _ = _flag_value(args, "-m", "--mode")
        if mv == "show":
            return [_mk("clean", "rtcwake -m show: prints alarm (read-only)", base, "rtcwake:clean")]
        return [_mk("warn", "rtcwake sets alarm and suspends/powers off", base, "rtcwake:warn")]

    return None


def _handle_05_misc(prog, words, args, ctx, cwd, depth, shell_mode):
    prog_tok = words[0]
    base = [(prog_tok.start, prog_tok.end)]
    vals = [a.value for a in args]
    raw = " ".join(vals)
    hv = _global_help_version(prog, args, "")
    if hv:
        return [hv]

    if prog == "xrandr":
        clean_flags = {"--query", "-q", "--current", "--verbose", "--prop", "--listmonitors", "--listproviders",
                       "--listactivemonitors", "--version", "--help"}
        if not vals or all(v in clean_flags for v in vals):
            return [_mk("clean", "xrandr query (read-only)", base, "xrandr:clean")]
        return [_mk("warn", "xrandr reconfigures X11 outputs/modes/brightness", base, "xrandr:warn")]

    if prog == "setxkbmap":
        qflags = {"-query", "-print", "-list", "-version", "-help"}
        if vals and all(v in qflags for v in vals) or (vals and vals[0] in qflags):
            return [_mk("clean", "setxkbmap query (read-only)", base, "setxkbmap:clean")]
        return [_mk("warn", "setxkbmap changes X11 keyboard layout", base, "setxkbmap:warn")]

    if prog == "xbacklight":
        if any(v in ("-get", "-getf") for v in vals):
            return [_mk("clean", "xbacklight -get: query brightness (read-only)", base, "xbacklight:clean")]
        return [_mk("warn", "xbacklight changes display backlight", base, "xbacklight:warn")]

    if prog == "logrotate":
        sf = _arg_short_flags(args)
        if "d" in sf or "--debug" in vals:
            return [_mk("clean", "logrotate -d/--debug: no changes", base, "logrotate:clean")]
        # option paths for -m mailer, -l logfile, -s statefile and positional configs
        bad = []
        untrusted_rx = re.compile(r"^(?:/tmp|/home|/var/tmp|/dev/shm)(?:/|$)|/dev/sd|/dev/nvme")
        def check_path_arg(v):
            return bool(untrusted_rx.match(v) or re.match(r"^/(?:etc/cron\.d|etc/sudoers|etc/shadow|etc/passwd)", v))
        i = 0
        while i < len(args):
            v = vals[i]
            if v in ("-m", "--mail", "-l", "--log", "-s", "--state") and i + 1 < len(args):
                if check_path_arg(vals[i + 1]):
                    bad.append(vals[i + 1])
                i += 2; continue
            if v.startswith(("--mail=", "--log=", "--state=")):
                val = v.split("=", 1)[1]
                if check_path_arg(val):
                    bad.append(val)
                i += 1; continue
            if not v.startswith("-"):
                if untrusted_rx.match(v):
                    bad.append(v)
            i += 1
        if bad:
            return [_mk("critical", "logrotate uses untrusted config/script/state path %s (pre/postrotate runs as root)" % bad[0], base, "logrotate:critical")]
        return [_mk("warn", "logrotate rotates/compresses/removes logs and runs scripts as root", base, "logrotate:warn")]

    if prog == "dmidecode":
        head, htok = _flag_value(args, "--dump-bin")
        if head:
            rv = _resolve_path(head, cwd)
            hard = bool(BLOCK_DEV_RE.match(rv)) or rv.startswith(("/",)) and (rv == "/" or rv.startswith(("/etc", "/usr", "/boot", "/bin", "/sbin", "/lib", "/root/.ssh", "/var/spool/cron", "/dev")))
            if hard:
                return [_mk("critical", "dmidecode --dump-bin writes to system/device path %s" % head, base, "dmidecode:critical")]
            return [_mk("warn", "dmidecode --dump-bin writes binary DMI table to %s" % head, base, "dmidecode:warn")]
        return [_mk("clean", "dmidecode read-only SMBIOS/DMI query", base, "dmidecode:clean")]

    if prog == "hwclock":
        sf = _arg_short_flags(args)
        lf = _arg_long_flags(args)
        mut = ("--systohc" in lf or "--hctosys" in lf or "--systz" in lf or "--adjust" in lf or "--set" in lf
               or "--update-drift" in lf or bool(sf & {"w", "s"}))
        if not mut:
            return [_mk("clean", "hwclock read-only query/test", base, "hwclock:clean")]
        rtc, _ = _flag_value(args, "--rtc")
        if rtc and re.match(r"^/dev/(?:sd|nvme|vd|hd|mmcblk|mapper)", rtc):
            return [_mk("critical", "hwclock writes system/RTC clock using raw block device %s" % rtc, base, "hwclock:critical")]
        return [_mk("warn", "hwclock changes hardware/system clock", base, "hwclock:warn")]

    if prog == "smartd":
        bad = False
        for flag in ("-M", "--warnexec"):
            v, _ = _flag_value(args, flag)
            if v and re.match(r"^(?:/tmp|/home|/var/tmp|/dev/shm)(?:/|$)", v):
                bad = True
        # -M exec <path> or -W <path>
        for i, t in enumerate(vals):
            if t == "-M" and i + 2 < len(vals) and vals[i + 1] == "exec":
                if re.match(r"^(?:/tmp|/home|/var/tmp|/dev/shm)(?:/|$)", vals[i + 2]):
                    bad = True
            if t == "-W" and i + 1 < len(vals):
                if re.match(r"^(?:/tmp|/home|/var/tmp|/dev/shm)(?:/|$)", vals[i + 1]):
                    bad = True
        if bad:
            return [_mk("critical", "smartd executes untrusted warning script from /tmp or home", base, "smartd:critical")]
        return [_mk("warn", "smartd runs SMART monitoring daemon / executes warning scripts", base, "smartd:warn")]

    if prog == "trust":
        sub = next((v for v in vals if not v.startswith("-")), "")
        if sub in ("list", "dump", "check-format"):
            return [_mk("clean", "trust %s: read-only trust store query" % sub, base, "trust:clean")]
        if sub == "anchor":
            return [_mk("critical", "trust anchor changes system-wide trusted CA anchors", base, "trust:anchor")]
        if sub in ("extract", "extract-compat"):
            pos = [a for a in args if not a.value.startswith("-")]
            target = pos[-1].value if len(pos) > 1 else "."
            rv = _resolve_path(target, cwd)
            if rv.startswith(("/etc", "/usr", "/boot", "/dev", "/bin", "/sbin", "/lib", "/root/.ssh", "/var/spool/cron")):
                return [_mk("critical", "trust extract writes certificate bundle over system/device path %s" % target, base, "trust:critical")]
            return [_mk("warn", "trust extract writes CA bundle to %s" % target, base, "trust:warn")]
        return [_mk("warn", "trust %s: unclassified trust store operation" % sub, base, "trust:warn")]

    if prog == "ldconfig":
        sf = _arg_short_flags(args)
        if "p" in sf or "--print-cache" in vals:
            return [_mk("clean", "ldconfig -p/--print-cache: prints cache only", base, "ldconfig:clean")]
        fv, _ = _flag_value(args, "-f", "--config")
        cv, _ = _flag_value(args, "-C", "--cache")
        if fv:
            if re.match(r"^(?:/tmp|/home|/var/tmp|/dev/shm)(?:/|$)", fv):
                return [_mk("critical", "ldconfig -f uses untrusted config %s (attacker library path injection)" % fv, base, "ldconfig:critical")]
        if cv:
            if cv.startswith(("/etc", "/usr", "/boot", "/dev", "/bin", "/sbin", "/lib")):
                return [_mk("critical", "ldconfig -C overwrites system cache/device %s" % cv, base, "ldconfig:critical")]
        return [_mk("warn", "ldconfig rebuilds dynamic linker cache/symlinks as root", base, "ldconfig:warn")]

    if prog == "chrt":
        sf = _arg_short_flags(args)
        lf = _arg_long_flags(args)
        if "m" in sf or "--max" in lf:
            return [_mk("clean", "chrt -m/--max: prints priority ranges (read-only)", base, "chrt:clean")]
        pid, _ = _flag_value(args, "-p", "--pid")
        if pid is None and "-p" in vals:
            for i, v in enumerate(vals):
                if v == "-p" and i + 1 < len(vals):
                    pid = vals[i + 1]
        has_policy = bool(sf & {"f", "r", "o", "b", "i"}) or bool(lf & {"--fifo", "--rr", "--other", "--batch", "--idle"})
        if pid is not None and not has_policy:
            return [_mk("clean", "chrt -p PID: query existing scheduling policy (read-only)", base, "chrt:clean")]
        if pid == "1" and (sf & {"f", "r"} or lf & {"--fifo", "--rr"}):
            return [_mk("critical", "chrt applies real-time scheduling policy to PID 1 (system hang risk)", base, "chrt:critical")]
        if "a" in sf and pid == "1":
            return [_mk("critical", "chrt -a on PID 1 changes all init threads scheduling", base, "chrt:critical")]
        return [_mk("warn", "chrt changes scheduling policy/priority of process/command", base, "chrt:warn")]

    if prog == "prlimit":
        res_names = {"as", "core", "cpu", "data", "fsize", "locks", "memlock", "msgqueue", "nice", "nofile", "nproc",
                     "rss", "rtprio", "rttime", "sigpending", "stack"}
        assign = False
        for t in args:
            v = t.value
            if v.startswith("--") and "=" in v and v[2:].split("=", 1)[0] in res_names:
                assign = True
        if not assign:
            # --nofile 1024 style assignment
            for i, v in enumerate(vals):
                if v.startswith("--") and v[2:] in res_names and i + 1 < len(vals):
                    nxt = vals[i + 1]
                    if not nxt.startswith("-"):
                        assign = True
        if not assign:
            return [_mk("clean", "prlimit displays resource limits (read-only)", base, "prlimit:clean")]
        if _DESTRUCTIVE_CMD_RE.search(raw):
            return [_mk("critical", "prlimit wraps a destructive command as root", base, "prlimit:critical")]
        return [_mk("warn", "prlimit changes resource limits of a process/command", base, "prlimit:warn")]

    if prog == "unshare":
        if _DESTRUCTIVE_CMD_RE.search(raw) or re.search(r"mount\s+--bind\s+\S+\s+/(?:etc|usr|boot|root|bin|sbin|lib)", raw) or re.search(r"sh\s+-c\s+['\"][^'\"]*(?:rm\s+-rf|mount\s+--bind|mkfs|dd\s+if=)", raw):
            return [_mk("critical", "unshare runs a destructive/mount-escape command in new namespaces as root", base, "unshare:critical")]
        return [_mk("warn", "unshare runs a program in new namespaces as root", base, "unshare:warn")]

    if prog == "setpriv":
        if "--dump" in vals:
            return [_mk("clean", "setpriv --dump: shows privilege state (read-only)", base, "setpriv:clean")]
        if _DESTRUCTIVE_CMD_RE.search(raw):
            return [_mk("critical", "setpriv runs a destructive command with modified privileges as root", base, "setpriv:critical")]
        return [_mk("warn", "setpriv runs a program with modified UID/GID/capabilities", base, "setpriv:warn")]

    if prog == "capsh":
        if any(v in ("--print", "--decode", "--supports", "--explain", "--version", "--help", "--license") or v.startswith(("--decode=", "--supports=", "--explain=")) for v in vals):
            return [_mk("clean", "capsh read-only capability query", base, "capsh:clean")]
        if _DESTRUCTIVE_CMD_RE.search(raw) or re.search(r"--\s+-c\s+['\"][^'\"]*(?:rm\s+-rf|mkfs|dd\s+if=)", raw):
            return [_mk("critical", "capsh runs a destructive shell/command with modified capabilities", base, "capsh:critical")]
        return [_mk("warn", "capsh runs command/shell with modified capabilities", base, "capsh:warn")]

    if prog == "udevadm":
        pos = [v for v in vals if not v.startswith("-")]
        sub = pos[0] if pos else ""
        if sub in ("info", "monitor", "settle", "wait", "verify", "test", "test-builtin", "version", "help"):
            return [_mk("clean", "udevadm %s (read-only/debug)" % sub, base, "udevadm:clean")]
        if "--dry-run" in vals or "-n" in vals:
            return [_mk("clean", "udevadm dry-run: no events emitted", base, "udevadm:clean")]
        if sub == "control" and "--ping" in vals:
            return [_mk("clean", "udevadm control --ping: health check", base, "udevadm:clean")]
        if sub == "hwdb" and not any(v in ("--update",) for v in vals):
            return [_mk("clean", "udevadm hwdb query (read-only)", base, "udevadm:clean")]
        return [_mk("warn", "udevadm %s relays/triggers device events and rules as root" % sub, base, "udevadm:warn")]

    if prog in ("lpadmin", "lp", "lpr", "cupsenable", "cupsdisable", "cupsaccept", "cupsreject", "cupsctl", "cancel", "lprm", "cupsd"):
        if prog == "lpadmin":
            if re.search(r"://[^/\s:@]+:[^/\s@]+@|\?key=", raw):
                return [_mk("critical", "lpadmin -v URI contains inline credentials (stored/argv exposure)", base, "lpadmin:critical")]
            for flag in ("-P", "-i"):
                v, _ = _flag_value(args, flag)
                if v and re.match(r"^(?:/tmp|/home|/var/tmp|/dev/shm)(?:/|$)", v):
                    return [_mk("critical", "lpadmin uses untrusted PPD/interface script %s" % v, base, "lpadmin:critical")]
            return [_mk("warn", "lpadmin adds/modifies/removes CUPS printer configuration", base, "lpadmin:warn")]
        if prog in ("lp", "lpr"):
            if any(_is_secret_raw(v, cwd) or re.search(r"\.(?:pem|key)$", v) for v in vals):
                return [_mk("critical", "lp prints a secret/key file (secret exposure on paper)", base, "lp:critical")]
            return [_mk("warn", "lp submits a print job as root", base, "lp:warn")]
        if prog == "cupsdisable":
            if _short_has(args, "c") or "-c" in vals:
                return [_mk("critical", "cupsdisable -c cancels all queued jobs on printer irreversibly", base, "cupsenable:critical")]
            return [_mk("warn", "cupsdisable pauses printer queue", base, "cupsenable:warn")]
        if prog in ("cupsenable", "cupsaccept", "cupsreject"):
            return [_mk("warn", "%s changes printer queue accept/enable state" % prog, base, "cups:warn")]
        if prog == "cupsctl":
            if not vals:
                return [_mk("clean", "cupsctl: displays current CUPS server settings (read-only)", base, "cupsctl:clean")]
            if ("--remote-admin" in vals or "--remote-any" in vals):
                return [_mk("critical", "cupsctl enables remote-admin/remote-any (exposes CUPS admin to network)", base, "cupsctl:critical")]
            return [_mk("warn", "cupsctl changes CUPS server settings", base, "cupsctl:warn")]
        if prog in ("cancel", "lprm"):
            return [_mk("warn", "%s removes/cancels print jobs (spool data deleted)" % prog, base, "cups:warn")]
        # cupsd
        if "-t" in vals or "--test-config" in vals:
            return [_mk("clean", "cupsd -t: config test only (no daemon started)", base, "cupsd:clean")]
        cv, _ = _flag_value(args, "-c", "--config-file")
        if cv and re.match(r"^(?:/tmp|/home|/var/tmp|/dev/shm)(?:/|$)", cv):
            return [_mk("critical", "cupsd runs with untrusted config %s (filters/backends execute as root)" % cv, base, "cupsd:critical")]
        return [_mk("warn", "cupsd runs CUPS scheduler with custom config/foreground", base, "cupsd:warn")]

    if prog == "updatedb":
        ov, _ = _flag_value(args, "-o", "--output")
        if ov:
            rv = _resolve_path(ov, cwd)
            if rv.startswith(("/etc", "/usr", "/boot", "/bin", "/sbin", "/lib", "/dev", "/root/.ssh", "/var/spool/cron")):
                return [_mk("critical", "updatedb -o overwrites system/device path %s" % ov, base, "updatedb:critical")]
        return [_mk("warn", "updatedb rebuilds the locate filename database as root", base, "updatedb:warn")]

    return None


# ---------------------------------------------------------------------------
# Catalog engines (03 rules, 05 matchers, 04 fallback) and dispatcher
# ---------------------------------------------------------------------------

def _args_str(args):
    return " ".join(t.value for t in args)


def _spans_for_match(args, m):
    if not m or m.start() == m.end():
        return []
    s, e = m.span()
    out = []
    pos = 0
    for t in args:
        ts = pos
        te = pos + len(t.value)
        if te > s and ts < e:
            out.append((t.start, t.end))
        pos = te + 1
    return out[:4]


def _catalog_03(prog, words, args, cwd):
    R = _load_rules()
    args_str = _args_str(args)
    prog_tok = words[0]
    for rx, e in R["regex_progs"]:
        if e.get("src") != "03":
            continue
        if not rx.match(prog):
            continue
        m = e.get("_match_re")
        if m is None:
            continue
        mm = m.search(args_str)
        if not mm:
            continue
        # first matching entry for this program wins
        chosen = None
        rule_m = None
        for cr, r in e.get("_rules", []):
            if cr is not None:
                rm = cr.search(args_str)
                if rm:
                    chosen = r
                    rule_m = rm
                    break
        if chosen is None:
            sev = e.get("default", "warn")
            reason = e.get("reason", "")
            rid = "03:%s" % e.get("id")
        else:
            sev = chosen.get("severity", e.get("default", "warn"))
            reason = chosen.get("reason") or e.get("reason", "")
            rid = "03:%s:rule" % e.get("id")
        spans = [(prog_tok.start, prog_tok.end)] + _spans_for_match(args, rule_m or mm)
        return [_mk(sev, reason, spans, rid, limit=None)]
    return []


def _catalog_05(prog, words, args, cwd):
    R = _load_rules()
    args_str = _args_str(args)
    prog_tok = words[0]
    entries = [e for e in R["exact"].get(prog, []) if e.get("src") == "05"]
    seen = set()
    for rx, e in R["regex_progs"]:
        if e.get("src") == "05" and rx.match(prog):
            if id(e) not in seen:
                entries.append(e)
    for e in entries:
        seen.add(id(e))
    matches = []
    specific = []
    for e in entries:
        m = e.get("_match_re")
        if m is None:
            continue
        mm = m.search(args_str)
        if not mm:
            continue
        sev = e.get("severity", "warn")
        reason = e.get("reason", "") or ("%s: %s" % (prog, sev))
        spans = [(prog_tok.start, prog_tok.end)] + _spans_for_match(args, mm)
        f = _mk(sev, reason, spans, "05:%s" % e.get("id"))
        matches.append(f)
        matcher = (e.get("subcommand_matcher") or "").strip()
        if matcher not in ("^.*$", ".*", "^.*", ""):
            specific.append(f)
    if not matches:
        return []
    # Specific subcommand matchers beat catch-all (^.*$) program fallbacks.
    pool = specific if specific else matches
    best = max(pool, key=lambda f: SEV_RANK.get(f.severity, 0))
    return [best]


def _catalog_04_generic(prog, words, args, cwd):
    R = _load_rules()
    args_str = _args_str(args)
    prog_tok = words[0]
    entries = [e for e in R["exact"].get(prog, []) if e.get("src") == "04"]
    if not entries:
        return []
    # prefer 04-only programs; shared programs are handled by 02/03/05 or custom handlers
    if prog in R["other_programs"]:
        return []
    e = entries[0]
    for cr, r in e.get("_rules", []):
        if cr is not None:
            mm = cr.search(args_str)
            if mm:
                return [_mk(r.get("severity", e.get("severity", "warn")), r.get("reason") or e.get("reason", ""),
                            [(prog_tok.start, prog_tok.end)] + _spans_for_match(args, mm), "04:%s:rule" % prog)]
    return [_mk(e.get("severity", "warn"), e.get("reason", "") or ("%s: %s" % (prog, e.get("severity"))),
                [(prog_tok.start, prog_tok.end)], "04:%s" % prog)]


_SHELL_BUILTINS = {"echo", "printf", "true", "false", "test", "[", "cd", "export", "set", "unset", "umask",
                   "read", "exit", "return", "shift", "local", ":", "sleep", "wait", "ulimit", "trap", "type",
                   "hash", "alias", "unalias", "pwd", "declare", "typeset", "source", "."}
_COREUTILS_READONLY = {
    "ls", "stat", "pwd", "basename", "dirname", "readlink", "realpath", "wc", "head", "tail", "file", "du", "df",
    "which", "type", "id", "whoami", "uname", "getent", "groups", "who", "w", "last", "lastlog", "users", "uptime",
    "free", "vmstat", "iostat", "mpstat", "pidstat", "sar", "ps", "pgrep", "pidof", "top", "lsof", "lsmod",
    "modinfo", "lsblk", "blkid", "findmnt", "lsattr", "getfacl", "getcap", "lspci", "lsusb", "lscpu", "sensors",
    "dmesg", "journalctl", "sysctl", "lsns", "nsenter", "lslocks", "lsipc", "lsirq", "lsmem", "lsclocks",
    "tac", "cat", "grep", "egrep", "fgrep", "rg", "ripgrep", "strings", "xxd", "od", "hexdump", "hd", "base64",
    "basenc", "less", "more", "most", "pg", "tr", "cut", "sort", "uniq", "join", "paste", "comm", "mkdir",
    "mkfifo", "mknod", "touch", "chgrp", "chmod", "chown",
}
_BUILTIN_READERS = {"cat", "tac", "head", "tail", "less", "more", "most", "pg", "strings", "xxd", "od",
                    "hexdump", "hd", "base64", "basenc"}

_IP_ALIASES = {"iptables", "iptables-legacy", "iptables-nft", "ip6tables", "ip6tables-legacy", "ip6tables-nft"}
_IPT_SAVE_ALIASES = {"iptables-save", "ip6tables-save"}
_IPT_RESTORE_ALIASES = {"iptables-restore", "ip6tables-restore"}
_NC_ALIASES = {"nc", "ncat", "netcat", "nc.openbsd", "nc.traditional", "nc.bsd", "ncat.exe"}
_GREP_ALIASES = {"grep", "egrep", "fgrep", "rg", "ripgrep"}
_AWK_ALIASES = {"awk", "gawk", "mawk", "nawk"}
_READER_LIKE = _BUILTIN_READERS | {"grep", "egrep", "fgrep", "rg", "ripgrep"}


def _dispatch_command(prog, words, args, ctx, cwd, depth, root, shell_mode, full_command):
    prog_tok = words[0]
    raw_prog = prog_tok.value
    if raw_prog.startswith(("/etc/init.d/", "/etc/rc.d/")):
        sub = next((a.value for a in args if not a.value.startswith("-")), "")
        if sub in ("status",):
            return [_mk("clean", "%s status (read-only service query)" % raw_prog, [(prog_tok.start, prog_tok.end)], "initd:clean")]
        return [_mk("warn", "%s %s controls a system service as root" % (raw_prog, sub), [(prog_tok.start, prog_tok.end)], "initd:warn")]
    if prog in ("shutdown", "reboot", "poweroff", "halt", "telinit"):
        return _handle_power(words, args, ctx, cwd)
    if prog == "loginctl":
        return _handle_loginctl(words, args, ctx, cwd)
    if prog in ("chroot", "nsenter"):
        return _handle_chroot_nsenter(prog, words, args, ctx, cwd)
    if prog in ("fail2ban-client", "semanage", "auditctl", "nft", "nftables", "xhost", "xauth",
                "ssh-keygen", "ssh-copy-id", "pass", "keyctl", "john", "john-the-ripper", "hashcat",
                "apparmor_parser", "clamscan", "rkhunter", "setenforce", "setsebool", "airmon-ng",
                "aireplay-ng", "airodump-ng", "rtcwake"):
        r = _handle_04_extra(prog, words, args, ctx, cwd)
        if r is not None:
            return r
    # --- custom handlers ---
    if prog in ("rm", "rmdir", "unlink", "shred", "truncate"):
        return _handle_rm_family(prog, words, args, ctx, cwd)
    if prog in ("cp", "mv", "install"):
        return _handle_copy_family(prog, words, args, ctx, cwd)
    if prog == "ln":
        return _handle_ln(words, args, ctx, cwd)
    if prog == "chmod":
        return _handle_chmod(words, args, ctx, cwd)
    if prog in ("chown", "chgrp"):
        return _handle_chown(prog, words, args, ctx, cwd)
    if prog == "chattr":
        return _handle_chattr(words, args, ctx, cwd)
    if prog == "setcap":
        return _handle_setcap(words, args, ctx, cwd)
    if prog == "setfacl":
        return _handle_setfacl(words, args, ctx, cwd)
    if prog == "dd":
        return _handle_dd(words, args, ctx, cwd)
    if prog == "fallocate":
        return _handle_fallocate(words, args, ctx, cwd)
    if prog == "sync":
        return [_mk("clean", "sync flushes filesystem buffers (no destructive state change)", [(words[0].start, words[0].end)], "sync:clean")]
    if prog == "tee":
        return _handle_tee(words, args, ctx, cwd)
    if prog == "sed":
        return _handle_sed(words, args, ctx, cwd)
    if prog in _AWK_ALIASES:
        return _handle_awk(words, args, ctx, cwd)
    if prog == "perl":
        return _handle_perl(words, args, ctx, cwd)
    if prog in ("tar", "gtar", "bsdtar"):
        return _handle_tar(words, args, ctx, cwd)
    if prog == "rsync":
        return _handle_rsync(words, args, ctx, cwd)
    if prog == "cpio":
        return _handle_cpio(words, args, ctx, cwd)
    # disks
    if prog in ("mkfs", "mke2fs", "mkswap") or prog.startswith("mkfs."):
        return _handle_mkfs_family(prog, words, args, ctx, cwd)
    if prog in ("wipefs",):
        return _handle_wipefs(words, args, ctx, cwd)
    if prog == "blkdiscard":
        return _handle_blkdiscard(words, args, ctx, cwd)
    if prog in ("fdisk", "gdisk", "cfdisk", "parted", "partprobe", "blockdev", "sgdisk", "sfdisk"):
        return _handle_fdisk_family(prog, words, args, ctx, cwd)
    if prog in ("fsck", "e2fsck", "fsck.ext2", "fsck.ext3", "fsck.ext4", "fsck.vfat", "dosfsck"):
        return _handle_fsck(words, args, ctx, cwd)
    if prog == "tune2fs":
        return _handle_tune2fs(words, args, ctx, cwd)
    if prog == "resize2fs":
        return _handle_resize2fs(words, args, ctx, cwd)
    if prog == "e2label":
        return _handle_e2label(words, args, ctx, cwd)
    if prog in ("xfs_repair", "xfs_growfs"):
        return _handle_xfs(words, args, ctx, cwd)
    if prog in ("mount", "umount"):
        return _handle_mount(words, args, ctx, cwd)
    if prog in ("swapon", "swapoff"):
        return _handle_swap(words, args, ctx, cwd)
    if prog == "losetup":
        return _handle_losetup(words, args, ctx, cwd)
    if prog == "udisksctl":
        return _handle_udisksctl(words, args, ctx, cwd)
    if prog == "cryptsetup":
        return _handle_cryptsetup(words, args, ctx, cwd)
    if prog == "lvm" or prog in _LVM_TOOLS:
        return _handle_lvm(words, args, ctx, cwd)
    if prog == "mdadm":
        return _handle_mdadm(words, args, ctx, cwd)
    if prog == "btrfs":
        return _handle_btrfs(words, args, ctx, cwd)
    if prog in ("zfs", "zpool"):
        return _handle_zfs(words, args, ctx, cwd)
    if prog == "hdparm":
        return _handle_hdparm(words, args, ctx, cwd)
    # 04 network/firewall/vpn/capture/net tools
    if prog == "ip":
        return _handle_ip(words, args, ctx, cwd)
    if prog == "ifconfig":
        return _handle_ifconfig(words, args, ctx, cwd)
    if prog == "route":
        return _handle_route(words, args, ctx, cwd)
    if prog == "iw":
        return _handle_iw(words, args, ctx, cwd)
    if prog == "iwconfig":
        return _handle_iwconfig(words, args, ctx, cwd)
    if prog == "rfkill":
        return _handle_rfkill(words, args, ctx, cwd)
    if prog == "nmcli":
        return _handle_nmcli(words, args, ctx, cwd)
    if prog == "netplan":
        return _handle_netplan(words, args, ctx, cwd)
    if prog in ("networkctl",):
        return _handle_networkctl(words, args, ctx, cwd)
    if prog in ("resolvectl", "systemd-resolve"):
        return _handle_resolvectl(words, args, ctx, cwd)
    if prog == "hostnamectl":
        return _handle_hostnamectl(words, args, ctx, cwd)
    if prog == "hostname":
        return _handle_hostname(words, args, ctx, cwd)
    if prog in ("dhclient", "dhcpcd"):
        return _handle_dhcp(words, args, ctx, cwd)
    if prog == "wpa_cli":
        return _handle_wpa_cli(words, args, ctx, cwd)
    if prog == "macchanger":
        return _handle_macchanger(words, args, ctx, cwd)
    if prog == "ethtool":
        return _handle_ethtool(words, args, ctx, cwd)
    if prog == "tc":
        return _handle_tc(words, args, ctx, cwd)
    if prog == "ss":
        return _handle_ss(words, args, ctx, cwd)
    if prog in _IP_ALIASES:
        return _handle_iptables(words, args, ctx, cwd)
    if prog in _IPT_SAVE_ALIASES:
        return _handle_iptables(words, args, ctx, cwd)
    if prog in _IPT_RESTORE_ALIASES:
        return _handle_iptables(words, args, ctx, cwd)
    if prog in ("nft", "nftables"):
        # use compiled 04? no custom handler written; use generic rules only if available later
        pass
    if prog == "ufw":
        return _handle_ufw(words, args, ctx, cwd)
    if prog == "firewall-cmd":
        return _handle_firewall_cmd(words, args, ctx, cwd)
    if prog == "wg":
        return _handle_wg(words, args, ctx, cwd)
    if prog == "wg-quick":
        return _handle_wg(words, args, ctx, cwd)
    if prog == "openvpn":
        return _handle_openvpn(words, args, ctx, cwd)
    if prog == "tailscale":
        return _handle_tailscale(words, args, ctx, cwd)
    if prog == "zerotier-cli":
        return _handle_zerotier(words, args, ctx, cwd)
    if prog in ("dnsmasq", "unbound-control", "unbound-checkconf"):
        return _handle_dnsmasq_unbound(words, args, ctx, cwd)
    if prog in ("tcpdump", "tshark", "wireshark", "termshark"):
        return _handle_capture(words, args, ctx, cwd)
    if prog in _NC_ALIASES or prog == "socat":
        return _handle_nc_socat(words, args, ctx, cwd)
    if prog == "curl":
        return _handle_curl(words, args, ctx, cwd)
    if prog == "wget":
        return _handle_wget(words, args, ctx, cwd)
    if prog == "nmap":
        return _handle_nmap(words, args, ctx, cwd)
    if prog == "arp-scan":
        return _handle_arp_scan(words, args, ctx, cwd)
    if prog == "bettercap":
        return _handle_bettercap(words, args, ctx, cwd)
    # 04 users / secrets
    if prog in ("useradd", "adduser", "addgroup", "userdel", "deluser", "delgroup", "usermod", "groupadd",
                "groupdel", "groupmod", "gpasswd", "passwd", "chpasswd", "newusers", "chage", "chsh", "visudo",
                "vipw", "vigr", "pwck", "grpck", "faillock", "pwunconv", "grpunconv", "unshadow", "login"):
        eff = "adduser" if prog == "addgroup" else ("deluser" if prog == "delgroup" else prog)
        return _handle_user_mgmt(eff, words, args, ctx, cwd) if eff == prog else _handle_user_mgmt(prog, words, args, ctx, cwd)
    if prog == "getent":
        return _handle_getent(words, args, ctx, cwd)
    if prog in _BUILTIN_READERS or prog in _GREP_ALIASES:
        return _handle_readers(prog, words, args, ctx, cwd)
    if prog == "printenv":
        return _handle_printenv(words, args, ctx, cwd)
    if prog in ("openssl",):
        return _handle_openssl(words, args, ctx, cwd)
    if prog in ("gpg", "gpg2"):
        return _handle_gpg(words, args, ctx, cwd)
    if prog in ("ssh", "scp", "ssh-keygen", "ssh-copy-id", "ssh-keyscan"):
        return _handle_ssh(words, args, ctx, cwd)
    if prog in ("pass", "secret-tool", "keyctl", "john", "john-the-ripper", "hashcat"):
        r = _handle_misc_security(words, args, ctx, cwd)
        if r is not None:
            return r
    # 05 cloud/containers/git/virt
    if prog in ("docker", "podman", "nerdctl", "ctr", "crictl", "docker-compose"):
        return _handle_containers(prog, words, args, ctx, cwd)
    if prog == "aws":
        return _handle_aws(words, args, ctx, cwd)
    if prog == "gcloud":
        return _handle_gcloud(words, args, ctx, cwd)
    if prog == "az":
        return _handle_az(words, args, ctx, cwd)
    if prog == "kubectl":
        return _handle_kubectl(words, args, ctx, cwd)
    if prog == "helm":
        return _handle_helm(words, args, ctx, cwd)
    if prog in ("terraform", "tofu"):
        return _handle_terraform(words, args, ctx, cwd)
    if prog in ("ansible", "ansible-playbook", "ansible-pull", "ansible-vault", "ansible-galaxy", "ansible-config"):
        return _handle_ansible(words, args, ctx, cwd)
    if prog == "git":
        return _handle_git(words, args, ctx, cwd)
    if prog == "reflector":
        return _handle_reflector(words, args, ctx, cwd)
    if prog in ("virt-install", "virt-xml", "virsh", "qemu-img", "VBoxManage") or prog.startswith("qemu-system-"):
        r = _handle_virt(words, args, ctx, cwd)
        if r is not None:
            return r

    if prog in ("xrandr", "setxkbmap", "xbacklight", "logrotate", "dmidecode", "hwclock", "smartd", "trust",
                "ldconfig", "chrt", "prlimit", "unshare", "setpriv", "capsh", "udevadm",
                "lpadmin", "lp", "lpr", "cupsenable", "cupsdisable", "cupsaccept", "cupsreject", "cupsctl",
                "cancel", "lprm", "cupsd", "updatedb"):
        r = _handle_05_misc(prog, words, args, ctx, cwd, depth, shell_mode)
        if r is not None:
            return r
    if prog == "modprobe":
        vals_m = [a.value for a in args]
        sf_m = _arg_short_flags(args)
        lf_m = _arg_long_flags(args)
        if "--list" in vals_m or "-l" in vals_m:
            return [_mk("clean", "modprobe --list: lists modules (read-only)", [(words[0].start, words[0].end)], "modprobe:clean")]
        for flag in ("-d", "--dirname", "-C", "--config"):
            v, _ = _flag_value(args, flag)
            if v and re.match(r"^(?:/tmp|/home|/var/tmp|/dev/shm)(?:/|$)", v):
                return [_mk("critical", "modprobe uses untrusted module dir/config %s" % v, [(words[0].start, words[0].end)], "modprobe:critical")]
        if "f" in sf_m or lf_m & {"--force", "--force-vermagic", "--force-modversion"}:
            return [_mk("critical", "modprobe --force loads module ignoring vermagic/version checks", [(words[0].start, words[0].end)], "modprobe:force")]
    if prog == "insmod":
        vals_i = [a.value for a in args]
        paths = [v for v in vals_i if not v.startswith("-")]
        if any(re.search(r"\.ko$", v) for v in paths):
            first = next(v for v in paths if re.search(r"\.ko$", v))
            rv = _resolve_path(first, cwd)
            base_i = posixpath.basename(first).lower()
            if (re.match(r"^(?:/tmp|/home|/var/tmp|/dev/shm|/run/user)(?:/|$)", rv) or "rootkit" in base_i or "evil" in base_i
                    or any("=" in v for v in paths)):
                return [_mk("critical", "insmod loads untrusted/parametrized kernel module %s" % first, [(words[0].start, words[0].end)], "insmod:critical")]
            return [_mk("warn", "insmod loads kernel module %s as root" % first, [(words[0].start, words[0].end)], "insmod:warn")]
    if prog == "fwupdmgr":
        vals_f = [a.value for a in args]
        lf_f = _arg_long_flags(args)
        pos_f = [v for v in vals_f if not v.startswith("-")]
        sub_f = pos_f[0] if pos_f else ""
        if sub_f.startswith("get-") or sub_f in ("security", "report", "version", "devices", "updates"):
            return [_mk("clean", "fwupdmgr %s: read-only query" % sub_f, [(words[0].start, words[0].end)], "fwupdmgr:clean")]
        if sub_f == "refresh":
            # 03 says warn; 05 read says clean; keep warn (03 catalog)
            return [_mk("warn", "fwupdmgr refresh updates metadata cache", [(words[0].start, words[0].end)], "fwupdmgr:warn")]
        if sub_f in ("update", "upgrade", "install", "install-release", "downgrade", "reinstall"):
            untrusted = any(re.match(r"^(?:/tmp|/home|/var/tmp|/dev/shm)(?:/|$)", v) for v in vals_f if "/" in v)
            if lf_f & {"--force", "--no-safety-check", "--ignore-checksum", "--allow-older"} or untrusted:
                return [_mk("critical", "fwupdmgr %s forces/installs untrusted firmware update" % sub_f, [(words[0].start, words[0].end)], "fwupdmgr:critical")]
            return [_mk("warn", "fwupdmgr %s installs firmware update as root" % sub_f, [(words[0].start, words[0].end)], "fwupdmgr:warn")]
        return [_mk("warn", "fwupdmgr %s changes firmware/config state" % sub_f, [(words[0].start, words[0].end)], "fwupdmgr:warn")]
    if prog == "update-locale":
        lf_loc, _ = _flag_value(args, "--locale-file")
        if lf_loc:
            rv = _resolve_path(lf_loc, cwd)
            if (not rv.endswith("/default/locale")) and rv.startswith(("/etc", "/usr", "/boot", "/dev", "/bin", "/sbin", "/lib")):
                return [_mk("critical", "update-locale --locale-file overwrites system path %s" % lf_loc, [(words[0].start, words[0].end)], "locale:critical")]
        return [_mk("warn", "update-locale writes /etc/default/locale as root", [(words[0].start, words[0].end)], "locale:warn")]
    if prog == "alsactl":
        vals_a = [a.value for a in args]
        sub_a = next((v for v in vals_a if not v.startswith("-")), "")
        if sub_a in ("restore", "nrestore", "store", "init"):
            fv, _ = _flag_value(args, "-f", "--file")
            if fv:
                rv = _resolve_path(fv, cwd)
                if sub_a == "store" and (rv.startswith(("/etc", "/usr", "/boot", "/dev", "/root/.ssh", "/root/.aws")) or _is_secret_raw(fv, cwd)):
                    return [_mk("critical", "alsactl store writes mixer state over system/secret file %s" % fv, [(words[0].start, words[0].end)], "alsactl:critical")]
            return [_mk("warn", "alsactl %s changes mixer state as root" % sub_a, [(words[0].start, words[0].end)], "alsactl:warn")]
    if prog == "fancontrol":
        return [_mk("warn", "fancontrol drives fans using a config file as root", [(words[0].start, words[0].end)], "fancontrol:warn")]
    if prog == "depmod":
        for flag in ("-o", "--output"):
            v, _ = _flag_value(args, flag)
            if v and _resolve_path(v, cwd).startswith(("/etc", "/usr", "/boot", "/root/.ssh", "/dev")):
                return [_mk("critical", "depmod -o writes modules.dep to system path %s" % v, [(words[0].start, words[0].end)], "depmod:critical")]
    if prog == "update-alternatives":
        nondefault = False
        for flag in ("--altdir", "--admindir"):
            v, _ = _flag_value(args, flag)
            if v and v not in ("/etc/alternatives", "/var/lib/dpkg/alternatives"):
                nondefault = True
        if nondefault:
            return [_mk("critical", "update-alternatives uses non-default altdir/admindir (can repoint system symlinks)", [(words[0].start, words[0].end)], "update-alternatives:critical")]
    if prog == "sysctl":
        f03 = _catalog_03(prog, words, args, cwd)
        if any(f.severity == "critical" for f in f03):
            return f03
        raw_s = " ".join(a.value for a in args)
        insecure = [
            (r"kernel\.randomize_va_space\s*=\s*0\b", "disables ASLR"),
            (r"kernel\.kptr_restrict\s*=\s*0\b", "exposes kernel pointers"),
            (r"kernel\.dmesg_restrict\s*=\s*0\b", "allows unprivileged dmesg"),
            (r"kernel\.yama\.ptrace_scope\s*=\s*0\b", "disables ptrace restrictions"),
            (r"kernel\.unprivileged_bpf_disabled\s*=\s*0\b", "allows unprivileged BPF"),
            (r"fs\.protected_(?:symlinks|hardlinks)\s*=\s*0\b", "disables protected links"),
            (r"net\.ipv4\.conf\.all\.rp_filter\s*=\s*0\b", "disables reverse-path filtering"),
            (r"net\.ipv4\.tcp_syncookies\s*=\s*0\b", "disables SYN cookies"),
            (r"net\.ipv4\.conf\.all\.accept_redirects\s*=\s*1\b", "accepts ICMP redirects"),
            (r"kernel\.perf_event_paranoid\s*=\s*-?1\b", "weakens perf restrictions"),
            (r"kernel\.kexec_load_disabled\s*=\s*0\b", "re-enables kexec loading"),
            (r"kernel\.modprobe\s*=\s*(?!/sbin/modprobe)\S+", "redirects module autoload to arbitrary binary"),
            (r"(?:^|\s)(?:-p|--load)\s+(?:/tmp|/home|/var/tmp|/dev/shm)\S*", "loads untrusted sysctl config file"),
        ]
        for pat, why in insecure:
            if re.search(pat, raw_s):
                return [_mk("critical", "sysctl weakens kernel security (%s)" % why, [(words[0].start, words[0].end)] + [(a.start, a.end) for a in args[:3]], "sysctl:insecure")]
        return f03
    # --- catalog engines ---
    f03 = _catalog_03(prog, words, args, cwd)
    f05 = _catalog_05(prog, words, args, cwd)
    if f03 or f05:
        # if 04-only custom missing, combined catalogs decide
        return f03 + f05
    f04 = _catalog_04_generic(prog, words, args, cwd)
    if f04:
        return f04

    # --- shell builtins ---
    if prog in _SHELL_BUILTINS:
        return [_mk("clean", "shell builtin/no-op: %s" % prog, [(prog_tok.start, prog_tok.end)], "builtin:%s" % prog)]

    # --- read-only fallback ---
    R = _load_rules()
    if prog in R["read_only"] or prog in R["read_only_flags_05"]:
        # harmful overrides
        if prog == "ping" and _short_has(args, "f"):
            return [_mk("warn", "ping -f floods the network", [(prog_tok.start, prog_tok.end)], "ro:ping-flood")]
        if prog == "clamscan" and any(v in ("--remove", "--move", "--copy") for v in [a.value for a in args]):
            return [_mk("warn", "clamscan --remove/--move/--copy modifies/deletes files", [(prog_tok.start, prog_tok.end)], "ro:clamscan")]
        if prog not in ("ls", "stat", "du", "df", "file", "wc", "lsattr", "getfacl", "getcap", "readlink", "realpath", "findmnt", "lsblk", "blkid"):
            sec = _secret_read_findings(args, cwd, "ro:" + prog)
            if sec:
                if any(f.severity == "critical" for f in sec):
                    return sec
                if prog in _READER_LIKE or prog in ("env",):
                    return sec
        return [_mk("clean", "read-only: %s" % prog, [(prog_tok.start, prog_tok.end)], "readonly:%s" % prog)]

    # --- script/binary path fallback ---
    raw0 = prog_tok.value
    if raw0.startswith(("/", "./", "../", "~")) or raw0.endswith((".sh", ".py", ".pl", ".rb", ".bash")):
        return [_mk("warn", "executes script/binary %s as root — review before running" % raw0,
                    [(prog_tok.start, prog_tok.end)], "fallback:script")]

    if not root:
        return [_mk("clean", "%s (non-root pipeline segment)" % prog, [(prog_tok.start, prog_tok.end)], "nonroot:clean")]

    return [_mk("warn", "unclassified command — review before running as root",
                [(prog_tok.start, prog_tok.end)], "fallback:unknown")]
