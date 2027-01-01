#!/usr/bin/env python3
"""PreToolUse guard for Bash: reject inline Python / sed file edits without reading.

Allows the command when it contains the override marker `# I_READ_THE_CODE`.
"""
import ast
import json
import os
import re
import shlex
import sys

MARKER_RE = re.compile(r'#\s*I_READ_THE_CODE\b')

SHELL_PREFIX = {
    'do', 'then', 'else', 'elif', 'if', 'while', 'until', 'time', '!',
    'sudo', 'command', 'env', 'builtin', 'nohup', 'xargs',
}

PY_HEREDOC_RE = re.compile(
    r'(?m)(?:^|[;&|]\s*)\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S+\s+)*(?:sudo\s+)?'
    r"(?:\S*/)?python(?:\d+(?:\.\d+)?)?\b[^\n]*<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?[^\n]*"
)

PY_WRITE_RE = re.compile(r'\bopen\s*\([^)\n]*,\s*(?:mode\s*=\s*)?[\'"][^\'"]*[wax+][^\'"]*[\'"]')
PY_DOT_OPEN_RE = re.compile(r'\.open\s*\(\s*(?:mode\s*=\s*)?[\'"][^\'"]*[wax+][^\'"]*[\'"]')
PY_MODIFY_RE = re.compile(
    r'\.(?:write_text|write_bytes|truncate)\s*\('
    r'|\bos\.(?:replace|rename|remove|unlink|rmdir|truncate)\s*\('
    r'|\bshutil\.(?:copy\w*|move|rmtree)\s*\('
    r'|\binplace\s*=\s*True\b'
)
PY_SED_RE = re.compile(r'\bsed\b[^\'"\n]{0,60}(?:-[A-Za-z]*i\b|--in-place)')


def split_segments(command):
    """Split a shell command into simple-command segments, respecting quotes."""
    segments, cur = [], []
    quote = None
    escape = False
    for ch in command:
        if escape:
            cur.append(ch)
            escape = False
            continue
        if ch == '\\' and quote != "'":
            cur.append(ch)
            escape = True
            continue
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "'\"":
            quote = ch
            cur.append(ch)
            continue
        if ch == '\n' or ch in ';|&()':
            if cur:
                segments.append(''.join(cur))
                cur = []
            continue
        cur.append(ch)
    if cur:
        segments.append(''.join(cur))
    return segments


def tokenize(segment):
    try:
        return shlex.split(segment, comments=False, posix=True)
    except ValueError:
        return segment.split()


def is_command_position(tokens, idx):
    if idx > 0 and tokens[idx - 1] in ('-exec', '-execdir', '--exec'):
        return True
    for tok in tokens[:idx]:
        if re.match(r'^[A-Za-z_][A-Za-z0-9_]*=', tok):
            continue
        if tok in SHELL_PREFIX or tok.startswith('-'):
            continue
        return False
    return True


def sed_in_place(tokens, idx):
    skip_next = False
    for tok in tokens[idx + 1:]:
        if skip_next:
            skip_next = False
            continue
        if tok == '--':
            break
        if tok in ('-e', '-f'):
            skip_next = True
            continue
        if tok.startswith('--in-place'):
            return True
        if tok.startswith('-') and not tok.startswith('--') and len(tok) > 1:
            if tok[1] in 'ef':
                continue
            if 'i' in tok[1:]:
                return True
    return False


PY_EXE_RE = re.compile(r'^python(?:\d+(?:\.\d+)?)?$')
SHELL_EXE_RE = re.compile(r'^(?:bash|sh|zsh|dash)$')


def python_inline_reason(command):
    codes, found = extract_inline_code(command)
    if not found:
        return None
    for code in codes:
        if code_modifies(code):
            return 'inline Python file edit'
    if not codes and regex_modifies(command):
        return 'inline Python file edit'
    return None


def extract_inline_code(command):
    codes = []
    found = False
    # Heredoc bodies: python ... <<EOF ... EOF
    for m in PY_HEREDOC_RE.finditer(command):
        found = True
        delim = m.group(1)
        body = []
        for line in command[m.end():].splitlines():
            if line.strip() == delim:
                break
            body.append(line)
        codes.append('\n'.join(body))
    # -c / stdin-dash arguments from simple command segments.
    for seg in split_segments(command):
        tokens = tokenize(seg)
        for idx, tok in enumerate(tokens):
            if not is_command_position(tokens, idx):
                continue
            if not PY_EXE_RE.match(os.path.basename(tok)):
                continue
            j = idx + 1
            while j < len(tokens):
                arg = tokens[j]
                if arg == '-c':
                    found = True
                    if j + 1 < len(tokens):
                        codes.append(tokens[j + 1])
                    break
                if arg.startswith('-') and 'c' in arg[1:] and len(arg) <= 3:
                    found = True
                    if j + 1 < len(tokens):
                        codes.append(tokens[j + 1])
                    break
                if arg == '-':
                    found = True
                    break
                if arg.startswith('-'):
                    j += 1
                    continue
                break
    return codes, found


def code_modifies(code):
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return regex_modifies(code)
    return ast_modifies_tree(tree)


def ast_modifies_tree(tree):
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        # builtin open(path, mode) / Path.open(mode)
        if isinstance(fn, ast.Name) and fn.id == 'open':
            mode = node.args[1] if len(node.args) >= 2 else None
            for kw in node.keywords:
                if kw.arg == 'mode':
                    mode = kw.value
            if mode is not None:
                if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
                    if re.search(r'[wax+]', mode.value):
                        return True
                else:
                    return True  # unknown mode could be write
        if isinstance(fn, ast.Attribute):
            if fn.attr == 'open' and node.args:
                mode = node.args[0]
                for kw in node.keywords:
                    if kw.arg == 'mode':
                        mode = kw.value
                if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
                    if re.search(r'[wax+]', mode.value):
                        return True
            if fn.attr in ('write_text', 'write_bytes', 'truncate'):
                return True
            if fn.attr in ('rename', 'replace', 'unlink', 'rmdir'):
                # Path.rename / Path.replace etc. (but not str.replace unless called on Path-ish attr? flag only 2+ args or known Path calls)
                if get_attr_name(fn.value) in ('Path', 'os', 'shutil', 'p', 'path'):
                    return True
            if fn.attr in ('copy', 'copy2', 'copyfile', 'copytree', 'move', 'rmtree'):
                if get_attr_name(fn.value) in ('shutil', 'os', 'path'):
                    return True
        for kw in node.keywords:
            if kw.arg == 'inplace' and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                return True
        if call_runs_sed(node):
            return True
    return False


def call_runs_sed(node):
    consts = [c.value for c in ast.walk(node) if isinstance(c, ast.Constant) and isinstance(c.value, str)]
    for c in consts:
        if re.search(r'\bsed\b', c) and re.search(r'(?:-[A-Za-z]*i\b|--in-place)', c):
            return True
    if any(os.path.basename(c) == 'sed' for c in consts):
        for c in consts:
            if c.startswith('--in-place'):
                return True
            if c.startswith('-') and not c.startswith('--') and 'i' in c[1:]:
                return True
    return False


def get_attr_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ''


def regex_modifies(code):
    if PY_WRITE_RE.search(code) or PY_DOT_OPEN_RE.search(code):
        return True
    if PY_MODIFY_RE.search(code):
        return True
    if PY_SED_RE.search(code):
        return True
    if re.search(r'(?:NamedTemporaryFile|TemporaryFile|mkstemp)', code) and '.write' in code:
        return True
    return False


DEV_TARGETS = {
    '/dev/null', '/dev/stdin', '/dev/stdout', '/dev/stderr', '/dev/tty', '/dev/zero',
}
HEREDOC_DELIM_RE = re.compile(r'<<-?\s*[\'"]?([A-Za-z_][A-Za-z0-9_]*)[\'"]?')


def strip_heredoc_bodies(command):
    """Drop heredoc body lines so redirect/comment scanning skips them."""
    out, delim = [], None
    for line in command.splitlines(keepends=True):
        if delim is not None:
            if line.strip() == delim:
                delim = None
            continue
        out.append(line)
        # A heredoc opener can appear after the command and another redirect.
        m = HEREDOC_DELIM_RE.search(line)
        if m and '<<<' not in line[m.start():m.start() + 3]:
            delim = m.group(1)
    return ''.join(out)


def _read_target(command, i):
    n = len(command)
    while i < n and command[i] in ' \t':
        i += 1
    if i >= n:
        return '', i
    if command[i] == '&':
        j = i + 1
        while j < n and (command[j].isdigit() or command[j] == '-'):
            j += 1
        if j > i + 1:
            return command[i:j], j
    out, quote = [], None
    while i < n:
        ch = command[i]
        if quote:
            if ch == quote:
                quote = None
                i += 1
                continue
            out.append(ch)
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            i += 1
            continue
        if ch == '\\' and i + 1 < n:
            out.append(command[i + 1])
            i += 2
            continue
        if ch in ' \t\n;|&()<>':
            break
        out.append(ch)
        i += 1
    return ''.join(out), i


def find_redirect_write(command):
    cmd = strip_heredoc_bodies(command)
    quote = None
    escape = False
    i, n = 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if escape:
            escape = False
            i += 1
            continue
        if ch == '\\' and quote != "'":
            escape = True
            i += 1
            continue
        if quote:
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            i += 1
            continue
        if ch == '#':
            j = cmd.find('\n', i)
            i = n if j < 0 else j + 1
            continue
        op = None
        after = i + 1
        if ch == '>' and i + 1 < n:
            nxt = cmd[i + 1]
            if nxt == '>':
                op, after = '>>', i + 2
            elif nxt == '|':
                op, after = '>|', i + 2
            elif nxt == '&':
                op, after = '>&', i + 2
            elif nxt == '(':
                i += 2  # process substitution >(...)
                continue
            else:
                op = '>'
        elif ch == '>' and i + 1 == n:
            op = '>'
        elif ch == '&' and i + 1 < n and cmd[i + 1] == '>':
            if i + 2 < n and cmd[i + 2] == '>':
                op, after = '&>>', i + 3
            else:
                op, after = '&>', i + 2
        elif ch == '<' and i + 1 < n and cmd[i + 1] == '>':
            op, after = '<>', i + 2
        if not op:
            i += 1
            continue
        target, ni = _read_target(cmd, after)
        i = max(ni, i + 1)
        if not target or target.startswith('&') and target[1:].isdigit():
            continue
        if op == '>&' and (target.isdigit() or target == '-'):
            continue
        if target in DEV_TARGETS or target.startswith('/dev/fd/') or target.startswith('/proc/self/fd/'):
            continue
        return f'shell redirection write ({op} {target})'
    return None


def find_tee_write(command):
    for seg in split_segments(command):
        tokens = tokenize(seg)
        for idx, tok in enumerate(tokens):
            if os.path.basename(tok) == 'tee' and is_command_position(tokens, idx):
                files = [t for t in tokens[idx + 1:] if not t.startswith('-') and t not in DEV_TARGETS]
                if files:
                    return 'tee file write'
    return None


def detect(command, depth=0):
    if not command or MARKER_RE.search(command):
        return None
    redirect = find_redirect_write(command)
    if redirect:
        return redirect
    tee = find_tee_write(command)
    if tee:
        return tee
    for seg in split_segments(command):
        tokens = tokenize(seg)
        for idx, tok in enumerate(tokens):
            if os.path.basename(tok) in ('sed', 'gsed') and is_command_position(tokens, idx) and sed_in_place(tokens, idx):
                return 'sed in-place edit'
            if depth < 2 and SHELL_EXE_RE.match(os.path.basename(tok)) and is_command_position(tokens, idx):
                # Unwrap `bash -c "..."` / `sh -c '...'`.
                j = idx + 1
                while j < len(tokens):
                    if tokens[j] == '-c' and j + 1 < len(tokens):
                        nested = detect(tokens[j + 1], depth + 1)
                        if nested:
                            return nested
                        break
                    if tokens[j].startswith('-') and 'c' in tokens[j][1:]:
                        if j + 1 < len(tokens):
                            nested = detect(tokens[j + 1], depth + 1)
                            if nested:
                                return nested
                        break
                    if tokens[j].startswith('-'):
                        j += 1
                        continue
                    break
    return python_inline_reason(command)


def main():
    try:
        data = json.load(sys.stdin)
        command = (data.get('tool_input') or {}).get('command', '')
    except Exception:
        return 0
    reason = detect(command)
    if not reason:
        return 0
    sys.stderr.write(
        f'BLOCKED: {reason} rejected without reading.\n'
        'Read the file first with the Read tool, then use the Edit/Write tools; '
        'or re-submit the same command with `# I_READ_THE_CODE` added as a comment to allow it.\n'
    )
    return 2


if __name__ == '__main__':
    sys.exit(main())
