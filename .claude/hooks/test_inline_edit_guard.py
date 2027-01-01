#!/usr/bin/env python3
"""Unit tests for inline_edit_guard."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import inline_edit_guard as g


class InlineEditGuardTests(unittest.TestCase):
    def test_blocks_sed_in_place_variants(self):
        for cmd in [
            "sed -i 's/a/b/' file.py",
            "sed -Ei 's/a/b/' file.py",
            "sed -ni '/x/p' file.py",
            "sed -i.bak 's/a/b/' file.py",
            "sed --in-place 's/a/b/' file.py",
            "cd /tmp && sed -i 's/a/b/' file.py",
            "find . -name '*.py' -exec sed -i 's/a/b/' {} \\;",
            "sudo gsed -i 's/a/b/' file.py",
            "sed -i -e 's/a/b/' -e 's/c/d/' file.py",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(g.detect(cmd), 'sed in-place edit', cmd)

    def test_allows_sed_reads_and_mentions(self):
        for cmd in [
            "sed -n '1,20p' file.py",
            "sed 's/a/b/' file.py",
            "grep 'sed -i' file.py | head",
            "echo sed -i",
            "sed -e 's/i/x/' file.py",
            "sed --expression 's/i/x/' file.py",
        ]:
            with self.subTest(cmd=cmd):
                self.assertIsNone(g.detect(cmd), cmd)

    def test_blocks_inline_python_writes(self):
        for cmd in [
            """python3 -c "open('file.py','w').write('x')" """,
            """python3 -c "from pathlib import Path; Path('file.py').write_text('x')" """,
            """python -u -c "import os; os.replace('a','b')" """,
            """python3 -c "open('file.py', mode='a').write('x')" """,
            """python3 -c "import shutil; shutil.copy('a','b')" """,
            """python3 -c "import pathlib; pathlib.Path('file.py').open('w').write('x')" """,
            """python3 - <<'PY'\nfrom pathlib import Path\nPath('file.py').write_text('x')\nPY""",
            """python3 - <<PY\nopen('/tmp/x', 'w').write('x')\nPY""",
            """python3 -c "import subprocess; subprocess.run(['sed','-i','s/a/b/','f'])" """,
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(g.detect(cmd), 'inline Python file edit', cmd)

    def test_allows_inline_python_reads_and_unrelated(self):
        for cmd in [
            """python3 -c "print(open('file.py').read())" """,
            """python3 -c "from pathlib import Path; print(Path('file.py').read_text())" """,
            """python3 -c "print('open(x, w)')" """,
            """python3 -c "import json; print(json.load(open('a.json', 'r')))" """,
            """python3 -m pytest -q""",
            """python3 script.py""",
            """echo "python3 -c \\"open('x','w')\\" " """,
        ]:
            with self.subTest(cmd=cmd):
                self.assertIsNone(g.detect(cmd), cmd)

    def test_blocks_shell_redirection_writes(self):
        for cmd in [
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
        ]:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(g.detect(cmd), cmd)

    def test_allows_safe_redirections_and_mentions(self):
        for cmd in [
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
            'echo "a >> b"',
            "echo hi # > /tmp/nope",
            "cat < input.txt",
            "echo x | tee /dev/null",
            "python3 - <<'PY'\nif 5 > 3:\n    print('ok')\nPY",
        ]:
            with self.subTest(cmd=cmd):
                self.assertIsNone(g.detect(cmd), cmd)

    def test_marker_allows_everything(self):
        for cmd in [
            "sed -i 's/a/b/' file.py # I_READ_THE_CODE",
            """python3 -c "open('file.py','w').write('x')" # I_READ_THE_CODE""",
            """python3 -c "open('file.py','w').write('x')  # I_READ_THE_CODE" """,
            "echo foo > /tmp/guardtest.txt # I_READ_THE_CODE",
            "echo x | tee file.py # I_READ_THE_CODE",
        ]:
            with self.subTest(cmd=cmd):
                self.assertIsNone(g.detect(cmd), cmd)


if __name__ == '__main__':
    unittest.main(verbosity=2)
