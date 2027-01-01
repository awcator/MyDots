package main

import "testing"

func TestBlocksSedInPlaceVariants(t *testing.T) {
	cases := []string{
		"sed -i 's/a/b/' file.py",
		"sed -Ei 's/a/b/' file.py",
		"sed -ni '/x/p' file.py",
		"sed -i.bak 's/a/b/' file.py",
		"sed --in-place 's/a/b/' file.py",
		"cd /tmp && sed -i 's/a/b/' file.py",
		"find . -name '*.py' -exec sed -i 's/a/b/' {} \\;",
		"sudo gsed -i 's/a/b/' file.py",
		"sed -i -e 's/a/b/' -e 's/c/d/' file.py",
	}
	for _, cmd := range cases {
		if got := detect(cmd, 0); got != "sed in-place edit" {
			t.Errorf("detect(%q) = %q, want sed in-place edit", cmd, got)
		}
	}
}

func TestAllowsSedReadsAndMentions(t *testing.T) {
	cases := []string{
		"sed -n '1,20p' file.py",
		"sed 's/a/b/' file.py",
		"grep 'sed -i' file.py | head",
		"echo sed -i",
		"sed -e 's/i/x/' file.py",
		"sed --expression 's/i/x/' file.py",
	}
	for _, cmd := range cases {
		if got := detect(cmd, 0); got != "" {
			t.Errorf("detect(%q) = %q, want allowed", cmd, got)
		}
	}
}

func TestBlocksInlinePythonWrites(t *testing.T) {
	cases := []string{
		`python3 -c "open('file.py','w').write('x')"`,
		`python3 -c "from pathlib import Path; Path('file.py').write_text('x')"`,
		`python -u -c "import os; os.replace('a','b')"`,
		`python3 -c "open('file.py', mode='a').write('x')"`,
		`python3 -c "import shutil; shutil.copy('a','b')"`,
		`python3 -c "import pathlib; pathlib.Path('file.py').open('w').write('x')"`,
		"python3 - <<'PY'\nfrom pathlib import Path\nPath('file.py').write_text('x')\nPY",
		"python3 - <<PY\nopen('/tmp/x', 'w').write('x')\nPY",
		`python3 -c "import subprocess; subprocess.run(['sed','-i','s/a/b/','f'])"`,
		`python3 -c "import wave; w=wave.open('/tmp/out.wav','wb')"`,
	}
	for _, cmd := range cases {
		if got := detect(cmd, 0); got != "inline Python file edit" {
			t.Errorf("detect(%q) = %q, want inline Python file edit", cmd, got)
		}
	}
}

func TestAllowsInlinePythonReadsAndUnrelated(t *testing.T) {
	cases := []string{
		`python3 -c "print(open('file.py').read())"`,
		`python3 -c "from pathlib import Path; print(Path('file.py').read_text())"`,
		`python3 -c "print('open(x, w)')"`,
		`python3 -c "import json; print(json.load(open('a.json', 'r')))"`,
		`python3 -c "import wave; w=wave.open('/tmp/user_voice.wav','rb'); print(w.getnframes())"`,
		"python3 -m pytest -q",
		"python3 script.py",
		`echo "python3 -c \"open('x','w')\""`,
	}
	for _, cmd := range cases {
		if got := detect(cmd, 0); got != "" {
			t.Errorf("detect(%q) = %q, want allowed", cmd, got)
		}
	}
}

func TestBlocksShellRedirectionWrites(t *testing.T) {
	cases := []string{
		"echo foo > /tmp/guardtest.txt",
		"echo foo >> file.py",
		"printf x >file",
		"cat a > b.py",
		"echo x 2> err.log",
		"echo x &> out.txt",
		"echo x > 'my file.txt'",
		"echo x | tee file.py",
		"tee -a notes.md",
		"cat <<EOF > file.py\nfoo\nEOF",
		"bash -c 'echo x > out.txt'",
	}
	for _, cmd := range cases {
		if got := detect(cmd, 0); got == "" {
			t.Errorf("detect(%q) = allowed, want blocked", cmd)
		}
	}
}

func TestAllowsSafeRedirectionsAndMentions(t *testing.T) {
	cases := []string{
		"cmd 2>/dev/null",
		"cmd >/dev/null 2>&1",
		"cmd >/dev/null 2>&1 | tee /dev/null",
		"cmd 2>&1",
		"cmd >&2",
		"cmd 2>&-",
		"cmd &>/dev/null",
		"cmd >/dev/stdout",
		"cmd >/dev/stderr",
		"cmd >/dev/fd/2",
		"cmd >/proc/self/fd/1",
		"cmd >/dev/tty",
		"cmd >/dev/zero",
		"echo 'foo > bar'",
		`echo "a >> b"`,
		"echo hi # > /tmp/nope",
		"cat < input.txt",
		"echo x | tee /dev/null",
		"python3 - <<'PY'\nif 5 > 3:\n    print('ok')\nPY",
	}
	for _, cmd := range cases {
		if got := detect(cmd, 0); got != "" {
			t.Errorf("detect(%q) = %q, want allowed", cmd, got)
		}
	}
}

func TestMarkerAllowsEverything(t *testing.T) {
	cases := []string{
		"sed -i 's/a/b/' file.py # I_READ_THE_FILE",
		`python3 -c "open('file.py','w').write('x')" # I_READ_THE_FILE`,
		`python3 -c "open('file.py','w').write('x')  # I_READ_THE_FILE"`,
		"echo foo > /tmp/guardtest.txt # I_READ_THE_FILE",
		"echo x | tee file.py # I_READ_THE_FILE",
	}
	for _, cmd := range cases {
		if got := detect(cmd, 0); got != "" {
			t.Errorf("detect(%q) = %q, want allowed", cmd, got)
		}
	}
}
