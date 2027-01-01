// PreToolUse guard for bash: reject inline Python / sed / shell-redirection file
// edits unless the command carries the bypass comment `# I_READ_THE_FILE`.
package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

var (
	markerRE     = regexp.MustCompile(`#\s*I_READ_THE_FILE\b`)
	heredocRE    = regexp.MustCompile(`(?m)(?:^|[;&|]\s*)\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S+\s+)*(?:sudo\s+)?(?:\S*/)?python(?:\d+(?:\.\d+)?)?\b[^\n]*<<-?\s*['"]?([A-Za-z_][A-Za-z0-9_]*)['"]?[^\n]*`)
	heredocDelim = regexp.MustCompile(`<<-?\s*['"]?([A-Za-z_][A-Za-z0-9_]*)['"]?`)
	pyExeRE      = regexp.MustCompile(`^python(?:\d+(?:\.\d+)?)?$`)
	shellExeRE   = regexp.MustCompile(`^(?:bash|sh|zsh|dash)$`)
	pyFallbackRE = []*regexp.Regexp{
		regexp.MustCompile(`(?i)\bopen\s*\([^)\n]*,\s*(?:mode\s*=\s*)?['"][^'"]*[wax+][^'"]*['"]`),
		regexp.MustCompile(`\.open\s*\(\s*(?:mode\s*=\s*)?['"][^'"]*[wax+][^'"]*['"]`),
		regexp.MustCompile(`\.(?:write_text|write_bytes|truncate)\s*\(`),
		regexp.MustCompile(`\bos\.(?:replace|rename|remove|unlink|rmdir|truncate)\s*\(`),
		regexp.MustCompile(`\bshutil\.(?:copy\w*|move|rmtree)\s*\(`),
		regexp.MustCompile(`\binplace\s*=\s*True\b`),
		regexp.MustCompile(`\bsed\b[^'"\n]{0,60}(?:-[A-Za-z]*i\b|--in-place)`),
	}
	sedStringRE = regexp.MustCompile(`\bsed\b.*(?:-[A-Za-z]*i\b|--in-place)`)
	modeLikeRE  = regexp.MustCompile(`^[rwaxbtu+]+$`)
)

var shellPrefix = map[string]bool{
	"do": true, "then": true, "else": true, "elif": true, "if": true,
	"while": true, "until": true, "time": true, "!": true, "sudo": true,
	"command": true, "env": true, "builtin": true, "nohup": true, "xargs": true,
}

var devTargets = map[string]bool{
	"/dev/null": true, "/dev/stdin": true, "/dev/stdout": true,
	"/dev/stderr": true, "/dev/tty": true, "/dev/zero": true,
}

var assignRE = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*=`)

func main() {
	var input struct {
		ToolInput struct {
			Command string `json:"command"`
		} `json:"tool_input"`
	}
	_ = json.NewDecoder(os.Stdin).Decode(&input)
	reason := detect(input.ToolInput.Command, 0)
	if reason == "" {
		os.Exit(0)
	}
	fmt.Fprintf(os.Stderr,
		"BLOCKED: %s rejected without reading.\n"+
			"Read the file first with the Read tool, then use the Edit, Write, or Update tools; "+
			"or re-submit the same command with the comment `# I_READ_THE_FILE` appended to allow it.\n",
		reason)
	os.Exit(2)
}

func detect(command string, depth int) string {
	if command == "" {
		return ""
	}
	if strings.Contains(command, "I_READ_THE_FILE") && markerRE.MatchString(command) {
		return ""
	}
	if strings.ContainsAny(command, "<>") {
		if r := findRedirectWrite(command); r != "" {
			return r
		}
	}
	if strings.Contains(command, "tee") && findTeeWrite(command) {
		return "tee file write"
	}
	if strings.Contains(command, "sed") || strings.Contains(command, "-c") {
		if r := findSedOrNested(command, depth); r != "" {
			return r
		}
	}
	if strings.Contains(command, "python") {
		return pythonInlineReason(command)
	}
	return ""
}

func findSedOrNested(command string, depth int) string {
	for _, seg := range splitSegments(command) {
		tokens := shellFields(seg)
		for idx, tok := range tokens {
			base := filepath.Base(tok)
			if (base == "sed" || base == "gsed") && isCommandPosition(tokens, idx) && sedInPlace(tokens, idx) {
				return "sed in-place edit"
			}
			if depth < 2 && shellExeRE.MatchString(base) && isCommandPosition(tokens, idx) {
				// Unwrap bash -c "..." / sh -c '...'.
				for j := idx + 1; j < len(tokens); j++ {
					a := tokens[j]
					if (a == "-c" || (strings.HasPrefix(a, "-") && !strings.HasPrefix(a, "--") && strings.Contains(a[1:], "c"))) && j+1 < len(tokens) {
						if r := detect(tokens[j+1], depth+1); r != "" {
							return r
						}
						break
					}
					if strings.HasPrefix(a, "-") {
						continue
					}
					break
				}
			}
		}
	}
	return ""
}

func splitSegments(command string) []string {
	var segments []string
	var cur []byte
	var quote byte
	escape := false
	for i := 0; i < len(command); i++ {
		ch := command[i]
		if escape {
			cur = append(cur, ch)
			escape = false
			continue
		}
		if ch == '\\' && quote != '\'' {
			cur = append(cur, ch)
			escape = true
			continue
		}
		if quote != 0 {
			cur = append(cur, ch)
			if ch == quote {
				quote = 0
			}
			continue
		}
		if ch == '\'' || ch == '"' {
			quote = ch
			cur = append(cur, ch)
			continue
		}
		if ch == '\n' || ch == ';' || ch == '|' || ch == '&' || ch == '(' || ch == ')' {
			if len(cur) > 0 {
				segments = append(segments, string(cur))
				cur = nil
			}
			continue
		}
		cur = append(cur, ch)
	}
	if len(cur) > 0 {
		segments = append(segments, string(cur))
	}
	return segments
}

func shellFields(seg string) []string {
	var out []string
	var cur []byte
	inTok := false
	var quote byte
	for i := 0; i < len(seg); i++ {
		ch := seg[i]
		if quote != 0 {
			if ch == quote {
				quote = 0
				continue
			}
			if quote == '"' && ch == '\\' && i+1 < len(seg) {
				nxt := seg[i+1]
				if nxt == '"' || nxt == '\\' || nxt == '$' || nxt == '`' || nxt == '\n' {
					cur = append(cur, nxt)
					i++
					continue
				}
			}
			cur = append(cur, ch)
			continue
		}
		if ch == ' ' || ch == '\t' || ch == '\n' || ch == '\r' {
			if inTok {
				out = append(out, string(cur))
				cur = nil
				inTok = false
			}
			continue
		}
		if ch == '\'' || ch == '"' {
			quote = ch
			inTok = true
			continue
		}
		if ch == '\\' && i+1 < len(seg) {
			cur = append(cur, seg[i+1])
			inTok = true
			i++
			continue
		}
		cur = append(cur, ch)
		inTok = true
	}
	if inTok {
		out = append(out, string(cur))
	}
	return out
}

func isCommandPosition(tokens []string, idx int) bool {
	if idx > 0 && (tokens[idx-1] == "-exec" || tokens[idx-1] == "-execdir" || tokens[idx-1] == "--exec") {
		return true
	}
	for _, tok := range tokens[:idx] {
		if assignRE.MatchString(tok) {
			continue
		}
		if shellPrefix[tok] || strings.HasPrefix(tok, "-") {
			continue
		}
		return false
	}
	return true
}

func sedInPlace(tokens []string, idx int) bool {
	skipNext := false
	for _, tok := range tokens[idx+1:] {
		if skipNext {
			skipNext = false
			continue
		}
		if tok == "--" {
			break
		}
		if tok == "-e" || tok == "-f" {
			skipNext = true
			continue
		}
		if strings.HasPrefix(tok, "--in-place") {
			return true
		}
		if strings.HasPrefix(tok, "-") && !strings.HasPrefix(tok, "--") && len(tok) > 1 {
			if tok[1] == 'e' || tok[1] == 'f' {
				continue
			}
			if strings.ContainsRune(tok[1:], 'i') {
				return true
			}
		}
	}
	return false
}

// ── shell redirection / tee ────────────────────────────────────────────────

func stripHeredocBodies(command string) string {
	var out []string
	delim := ""
	for _, line := range strings.SplitAfter(command, "\n") {
		if delim != "" {
			if strings.TrimSpace(line) == delim {
				delim = ""
			}
			continue
		}
		out = append(out, line)
		loc := heredocDelim.FindStringSubmatchIndex(line)
		if loc != nil {
			// Ignore here-strings <<<.
			if loc[0] == 0 || !strings.HasSuffix(line[:loc[0]], "<") {
				delim = line[loc[2]:loc[3]]
			}
		}
	}
	return strings.Join(out, "")
}

func readRedirectTarget(cmd string, i int) (string, int) {
	n := len(cmd)
	for i < n && (cmd[i] == ' ' || cmd[i] == '\t') {
		i++
	}
	if i >= n {
		return "", i
	}
	if cmd[i] == '&' {
		j := i + 1
		for j < n && (cmd[j] == '-' || (cmd[j] >= '0' && cmd[j] <= '9')) {
			j++
		}
		if j > i+1 {
			return cmd[i:j], j
		}
	}
	var out []byte
	var quote byte
	for i < n {
		ch := cmd[i]
		if quote != 0 {
			if ch == quote {
				quote = 0
				i++
				continue
			}
			out = append(out, ch)
			i++
			continue
		}
		if ch == '\'' || ch == '"' {
			quote = ch
			i++
			continue
		}
		if ch == '\\' && i+1 < n {
			out = append(out, cmd[i+1])
			i += 2
			continue
		}
		if strings.ContainsRune(" \t\n;|&()<>", rune(ch)) {
			break
		}
		out = append(out, ch)
		i++
	}
	return string(out), i
}

func findRedirectWrite(command string) string {
	cmd := stripHeredocBodies(command)
	var quote byte
	escape := false
	n := len(cmd)
	for i := 0; i < n; i++ {
		ch := cmd[i]
		if escape {
			escape = false
			continue
		}
		if ch == '\\' && quote != '\'' {
			escape = true
			continue
		}
		if quote != 0 {
			if ch == quote {
				quote = 0
			}
			continue
		}
		if ch == '\'' || ch == '"' {
			quote = ch
			continue
		}
		if ch == '#' {
			j := strings.IndexByte(cmd[i:], '\n')
			if j < 0 {
				break
			}
			i += j
			continue
		}
		op := ""
		after := i + 1
		if ch == '>' {
			if i+1 < n {
				switch cmd[i+1] {
				case '>':
					op, after = ">>", i+2
				case '|':
					op, after = ">|", i+2
				case '&':
					op, after = ">&", i+2
				case '(':
					i++
					continue
				default:
					op = ">"
				}
			} else {
				op = ">"
			}
		} else if ch == '&' && i+1 < n && cmd[i+1] == '>' {
			if i+2 < n && cmd[i+2] == '>' {
				op, after = "&>>", i+3
			} else {
				op, after = "&>", i+2
			}
		} else if ch == '<' && i+1 < n && cmd[i+1] == '>' {
			op, after = "<>", i+2
		}
		if op == "" {
			continue
		}
		target, ni := readRedirectTarget(cmd, after)
		if ni > i {
			i = ni - 1
		}
		if target == "" {
			continue
		}
		if strings.HasPrefix(target, "&") && (target[1:] == "-" || allDigits(target[1:])) {
			continue
		}
		if op == ">&" && (target == "-" || allDigits(target)) {
			continue
		}
		if devTargets[target] || strings.HasPrefix(target, "/dev/fd/") || strings.HasPrefix(target, "/proc/self/fd/") {
			continue
		}
		return fmt.Sprintf("shell redirection write (%s %s)", op, target)
	}
	return ""
}

func allDigits(s string) bool {
	if s == "" {
		return false
	}
	for i := 0; i < len(s); i++ {
		if s[i] < '0' || s[i] > '9' {
			return false
		}
	}
	return true
}

func findTeeWrite(command string) bool {
	for _, seg := range splitSegments(command) {
		tokens := shellFields(seg)
		for idx, tok := range tokens {
			if filepath.Base(tok) == "tee" && isCommandPosition(tokens, idx) {
				for _, t := range tokens[idx+1:] {
					if !strings.HasPrefix(t, "-") && !devTargets[t] {
						return true
					}
				}
			}
		}
	}
	return false
}

// ── inline Python ──────────────────────────────────────────────────────────

func pythonInlineReason(command string) string {
	codes, found := extractInlineCode(command)
	if !found {
		return ""
	}
	for _, code := range codes {
		if pyCodeModifies(code) {
			return "inline Python file edit"
		}
	}
	if len(codes) == 0 {
		for _, re := range pyFallbackRE {
			if re.MatchString(command) {
				return "inline Python file edit"
			}
		}
	}
	return ""
}

func extractInlineCode(command string) (codes []string, found bool) {
	for _, m := range heredocRE.FindAllStringSubmatchIndex(command, -1) {
		found = true
		delim := command[m[2]:m[3]]
		body := command[m[1]:]
		var lines []string
		for _, line := range strings.Split(body, "\n") {
			if strings.TrimSpace(line) == delim {
				break
			}
			lines = append(lines, line)
		}
		codes = append(codes, strings.Join(lines, "\n"))
	}
	for _, seg := range splitSegments(command) {
		tokens := shellFields(seg)
		for idx, tok := range tokens {
			if !isCommandPosition(tokens, idx) || !pyExeRE.MatchString(filepath.Base(tok)) {
				continue
			}
			for j := idx + 1; j < len(tokens); j++ {
				arg := tokens[j]
				if arg == "-c" {
					found = true
					if j+1 < len(tokens) {
						codes = append(codes, tokens[j+1])
					}
					break
				}
				if strings.HasPrefix(arg, "-") && !strings.HasPrefix(arg, "--") && strings.Contains(arg[1:], "c") && len(arg) <= 3 {
					found = true
					if j+1 < len(tokens) {
						codes = append(codes, tokens[j+1])
					}
					break
				}
				if arg == "-" {
					found = true
					break
				}
				if strings.HasPrefix(arg, "-") {
					continue
				}
				break
			}
		}
	}
	return codes, found
}

type pyTok struct {
	kind byte // 'i' ident, 's' string, 'p' punct
	val  string
}

func isIdentStart(ch byte) bool {
	return ch == '_' || (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z')
}

func isIdentChar(ch byte) bool {
	return isIdentStart(ch) || (ch >= '0' && ch <= '9')
}

func lexPython(code string) []pyTok {
	var toks []pyTok
	n := len(code)
	for i := 0; i < n; {
		ch := code[i]
		if ch == ' ' || ch == '\t' || ch == '\r' || ch == '\n' {
			i++
			continue
		}
		if ch == '#' {
			for i < n && code[i] != '\n' {
				i++
			}
			continue
		}
		if ch == '\'' || ch == '"' {
			quote := ch
			triple := i+2 < n && code[i+1] == quote && code[i+2] == quote
			if triple {
				i += 3
			} else {
				i++
			}
			var b strings.Builder
			for i < n {
				if triple && i+2 < n && code[i] == quote && code[i+1] == quote && code[i+2] == quote {
					i += 3
					break
				}
				if !triple && code[i] == quote {
					i++
					break
				}
				if code[i] == '\\' && i+1 < n {
					b.WriteByte(code[i+1])
					i += 2
					continue
				}
				if !triple && code[i] == '\n' {
					i++
					break
				}
				b.WriteByte(code[i])
				i++
			}
			toks = append(toks, pyTok{'s', b.String()})
			continue
		}
		if isIdentStart(ch) {
			j := i + 1
			for j < n && isIdentChar(code[j]) {
				j++
			}
			toks = append(toks, pyTok{'i', code[i:j]})
			i = j
			continue
		}
		if ch >= '0' && ch <= '9' {
			j := i + 1
			for j < n && (isIdentChar(code[j]) || code[j] == '.') {
				j++
			}
			toks = append(toks, pyTok{'n', code[i:j]})
			i = j
			continue
		}
		toks = append(toks, pyTok{'p', string(ch)})
		i++
	}
	return toks
}

func splitCallArgs(toks []pyTok, openIdx int) [][]pyTok {
	var args [][]pyTok
	var cur []pyTok
	depth := 0
	for i := openIdx + 1; i < len(toks); i++ {
		t := toks[i]
		if t.kind == 'p' {
			switch t.val {
			case "(", "[", "{":
				depth++
			case ")", "]", "}":
				if depth == 0 {
					if len(cur) > 0 {
						args = append(args, cur)
					}
					return args
				}
				depth--
			case ",":
				if depth == 0 {
					args = append(args, cur)
					cur = nil
					continue
				}
			}
		}
		cur = append(cur, t)
	}
	if len(cur) > 0 {
		args = append(args, cur)
	}
	return args
}

func writeModeInArg(arg []pyTok) (specified bool, writes bool) {
	if len(arg) == 0 {
		return false, false
	}
	// Keyword mode=...
	if len(arg) >= 2 && arg[0].kind == 'i' && arg[1].kind == 'p' && arg[1].val == "=" {
		if arg[0].val != "mode" {
			return false, false
		}
		arg = arg[2:]
		specified = true
	} else {
		specified = true
	}
	hasString := false
	for _, t := range arg {
		if t.kind == 's' {
			hasString = true
			if strings.ContainsAny(t.val, "wax+") {
				return true, true
			}
		}
	}
	if !hasString {
		return specified, true // unknown mode expression: be conservative
	}
	return specified, false
}

func pyCodeModifies(code string) bool {
	toks := lexPython(code)
	hasTemp := false
	for _, t := range toks {
		if t.kind == 'i' && (t.val == "NamedTemporaryFile" || t.val == "TemporaryFile" || t.val == "mkstemp") {
			hasTemp = true
		}
	}
	hasPath := false
	for _, t := range toks {
		if t.kind == 'i' && t.val == "Path" {
			hasPath = true
		}
	}
	for i := 0; i < len(toks); i++ {
		t := toks[i]
		if t.kind == 'i' {
			// inplace = True
			if t.val == "inplace" && i+2 < len(toks) && toks[i+1].val == "=" && toks[i+2].kind == 'i' && toks[i+2].val == "True" {
				return true
			}
			// open(...) or something.open(...)
			if t.val == "open" && i+1 < len(toks) && toks[i+1].val == "(" {
				method := i > 0 && toks[i-1].val == "."
				args := splitCallArgs(toks, i+1)
				var positional [][]pyTok
				for _, arg := range args {
					if len(arg) >= 2 && arg[0].kind == 'i' && arg[1].kind == 'p' && arg[1].val == "=" {
						if arg[0].val == "mode" {
							if specified, writes := writeModeInArg(arg[2:]); specified && writes {
								return true
							}
						}
						continue
					}
					positional = append(positional, arg)
				}
				if method {
					// Path.open(mode=...) / io.open(name, mode=...)
					for _, arg := range positional {
						if len(arg) == 1 && arg[0].kind == 's' && modeLikeRE.MatchString(arg[0].val) {
							if strings.ContainsAny(arg[0].val, "wax+") {
								return true
							}
							break
						}
					}
				} else if len(positional) >= 2 {
					if len(positional[1]) == 1 && positional[1][0].kind == 's' {
						if modeLikeRE.MatchString(positional[1][0].val) && strings.ContainsAny(positional[1][0].val, "wax+") {
							return true
						}
					} else if len(positional[1]) > 0 && positional[1][0].kind != 's' {
						return true // unknown mode expression
					}
				}
				continue
			}
			if t.val == "os" && i+2 < len(toks) && toks[i+1].val == "." && toks[i+2].kind == 'i' {
				switch toks[i+2].val {
				case "replace", "rename", "remove", "unlink", "rmdir", "truncate":
					return true
				}
			}
			if t.val == "shutil" && i+2 < len(toks) && toks[i+1].val == "." && toks[i+2].kind == 'i' {
				switch toks[i+2].val {
				case "copy", "copy2", "copyfile", "copytree", "move", "rmtree":
					return true
				}
			}
			if hasPath && i+2 < len(toks) && toks[i+1].val == "." && toks[i+2].kind == 'i' {
				switch toks[i+2].val {
				case "rename", "replace", "unlink", "rmdir":
					return true
				}
			}
		}
		if t.kind == 'p' && t.val == "." && i+1 < len(toks) && toks[i+1].kind == 'i' {
			m := toks[i+1].val
			if m == "write_text" || m == "write_bytes" || m == "truncate" {
				return true
			}
			if hasTemp && m == "write" {
				return true
			}
		}
		if t.kind == 's' {
			if sedStringRE.MatchString(t.val) {
				return true
			}
		}
	}
	// subprocess / os.system list or command strings invoking sed -i.
	var strs []string
	for _, t := range toks {
		if t.kind == 's' {
			strs = append(strs, t.val)
		}
	}
	hasSed := false
	hasInPlace := false
	for _, s := range strs {
		if filepath.Base(s) == "sed" {
			hasSed = true
		}
		if s == "--in-place" || (strings.HasPrefix(s, "-") && !strings.HasPrefix(s, "--") && strings.Contains(s[1:], "i")) {
			hasInPlace = true
		}
	}
	return hasSed && hasInPlace
}
