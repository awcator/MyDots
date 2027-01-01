#!/usr/bin/env python3
"""Unit tests for narrator.py (transcript event parsing, tool narration, integration loop)."""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('narrator', HERE / 'narrator.py')
n = importlib.util.module_from_spec(spec)
spec.loader.exec_module(n)


def line(d):
    return json.dumps(d)


class NarratorTests(unittest.TestCase):
    def test_describe_tools(self):
        self.assertEqual(n.describe_tool('Bash', {'description': 'Check logs'}), "Next I'm running: Check logs.")
        self.assertEqual(n.describe_tool('Edit', {'file_path': '/tmp/a/b.py'}), "I'm updating b.py.")
        self.assertEqual(n.describe_tool('Read', {'file_path': '/x/notes.md'}), "I'm reading notes.md.")
        self.assertEqual(n.describe_tool('Grep', {}), "I'm searching the files.")
        self.assertEqual(n.describe_tool('Agent', {'description': 'Audit repo'}), "I'm running a helper task: Audit repo.")
        self.assertEqual(n.describe_tool('TodoWrite', {}), '')
        self.assertEqual(n.describe_tool('mcp__foo__bar_baz', {}), "I'm using bar baz.")

    def test_clean_text(self):
        out = n.clean_text('Use `CLAUDE_VOICE_MAX_CHARS` and `' + 'x' * 60 + '`.\n```js\ncode()\n```\nDone.')
        self.assertIn('`CLAUDE_VOICE_MAX_CHARS`', out)
        self.assertNotIn('x' * 30, out)
        self.assertNotIn('code()', out)
        self.assertIn('Done.', out)

    def test_parse_tool_event(self):
        ev = n.parse_line(line({'type': 'assistant', 'isSidechain': False,
            'message': {'role': 'assistant', 'stop_reason': 'tool_use', 'content': [
                {'type': 'tool_use', 'name': 'Bash', 'input': {'description': 'Run tests'}}]}}))
        self.assertEqual(ev, [{'type': 'tool', 'desc': "Next I'm running: Run tests."}])

    def test_parse_final_skips_text(self):
        ev = n.parse_line(line({'type': 'assistant', 'isSidechain': False,
            'message': {'role': 'assistant', 'stop_reason': 'end_turn', 'content': [
                {'type': 'text', 'text': 'All done now.'}]}}))
        self.assertEqual(ev, [{'type': 'final'}])

    def test_parse_thinking_block(self):
        ev = n.parse_line(line({'type': 'assistant', 'isSidechain': False,
            'message': {'stop_reason': 'tool_use', 'content': [
                {'type': 'thinking', 'thinking': 'The user wants the largest folder checked first.'},
                {'type': 'tool_use', 'name': 'Bash', 'input': {'description': 'Scan home'}}]}}))
        self.assertEqual(ev[0]['type'], 'thinking')
        self.assertIn('largest folder', ev[0]['text'])
        self.assertEqual(ev[1]['type'], 'tool')

    def test_summarize_thinking_default_two_sentences(self):
        sents = [f'Sentence {i} has a clear point.' for i in range(1, 16)]
        out = n.summarize_thinking(' '.join(sents))
        self.assertIn('Sentence 1 ', out)
        self.assertIn('Sentence 2 ', out)
        self.assertNotIn('Sentence 3 ', out)
        out3 = n.summarize_thinking(' '.join(sents), max_sentences=3)
        self.assertIn('Sentence 3 ', out3)
        self.assertNotIn('Sentence 4 ', out3)
        shortt = 'Only two sentences here. This is the second one.'
        self.assertEqual(n.summarize_thinking(shortt), shortt)

    def test_run_speaks_thinking_instead_of_tool_ack(self):
        fd, tp = tempfile.mkstemp(suffix='.jsonl'); os.close(fd)
        vo = tempfile.NamedTemporaryFile(delete=False); vo.close()
        spoken = []
        old = (n.VOICE_ON, n.PIDFILE, n.narrate)
        n.VOICE_ON = vo.name; n.PIDFILE = tempfile.mktemp(); n.narrate = lambda text, timeout=120: spoken.append(text) or True
        try:
            with open(tp, 'w') as f:
                f.write(line({'type': 'assistant', 'isSidechain': False,
                              'message': {'stop_reason': 'tool_use', 'content': [
                                  {'type': 'thinking', 'thinking': 'Let me inspect the disk usage first.'},
                                  {'type': 'tool_use', 'name': 'Bash', 'input': {'description': 'Scan home'}}]}}) + '\n')
                f.write(line({'type': 'assistant', 'isSidechain': False,
                              'message': {'stop_reason': 'end_turn', 'content': [
                                  {'type': 'text', 'text': 'Final.'}]}}) + '\n')
            n.run(tp, 0)
        finally:
            n.VOICE_ON, n.PIDFILE, n.narrate = old
            try: os.unlink(tp)
            except OSError: pass
            try: os.unlink(vo.name)
            except OSError: pass
        self.assertEqual(len(spoken), 1)
        self.assertIn("I'm thinking:", spoken[0])
        self.assertIn('disk usage', spoken[0])
        self.assertIn("I'll keep going and update you", spoken[0])
        self.assertNotIn("I'm on it", spoken[0])

    def test_parse_intermediate_text(self):
        ev = n.parse_line(line({'type': 'assistant', 'isSidechain': False,
            'message': {'role': 'assistant', 'stop_reason': None, 'content': [
                {'type': 'text', 'text': 'I will check the logs first.'}]}}))
        self.assertEqual(ev[0]['type'], 'text')
        self.assertIn('logs', ev[0]['text'])

    def test_parse_ignores_sidechain_and_user(self):
        self.assertEqual(n.parse_line(line({'type': 'assistant', 'isSidechain': True,
            'message': {'stop_reason': None, 'content': [{'type': 'text', 'text': 'side text'}]}})), [])
        self.assertEqual(n.parse_line(line({'type': 'user', 'message': {'content': 'hi'}})), [])

    def test_run_narrates_ack_text_and_stops_on_final(self):
        import threading, time
        fd, tp = tempfile.mkstemp(suffix='.jsonl'); os.close(fd)
        vo = tempfile.NamedTemporaryFile(delete=False); vo.close()
        spoken = []
        old = (n.VOICE_ON, n.PIDFILE, n.narrate)
        n.VOICE_ON = vo.name; n.PIDFILE = tempfile.mktemp()
        n.narrate = lambda text, timeout=120: spoken.append(text) or True
        try:
            with open(tp, 'w') as f:
                f.write(line({'type': 'assistant', 'isSidechain': False,
                              'message': {'stop_reason': 'tool_use', 'content': [
                                  {'type': 'tool_use', 'name': 'Read', 'input': {'file_path': '/a/b.py'}}]}}) + '\n')
            th = threading.Thread(target=n.run, args=(tp, 0), daemon=True); th.start()
            for _ in range(40):
                if spoken: break
                time.sleep(0.05)
            with open(tp, 'a') as f:
                f.write(line({'type': 'assistant', 'isSidechain': False,
                              'message': {'stop_reason': 'tool_use', 'content': [
                                  {'type': 'text', 'text': 'I found the problem and am fixing it now.'}]}}) + '\n')
            for _ in range(40):
                if any('I found the problem' in s for s in spoken): break
                time.sleep(0.05)
            with open(tp, 'a') as f:
                f.write(line({'type': 'assistant', 'isSidechain': False,
                              'message': {'stop_reason': 'end_turn', 'content': [
                                  {'type': 'text', 'text': 'Final reply should not be narrated.'}]}}) + '\n')
            th.join(timeout=2)
            self.assertFalse(th.is_alive())
        finally:
            n.VOICE_ON, n.PIDFILE, n.narrate = old
            try: os.unlink(tp)
            except OSError: pass
            try: os.unlink(vo.name)
            except OSError: pass
        self.assertTrue(any("I'm on it" in s for s in spoken))
        self.assertTrue(any('I found the problem' in s for s in spoken))
        self.assertFalse(any('Final reply' in s for s in spoken))

    def test_run_speaks_thinking_instead_of_tool_ack(self):
        import threading, time
        fd, tp = tempfile.mkstemp(suffix='.jsonl'); os.close(fd)
        vo = tempfile.NamedTemporaryFile(delete=False); vo.close()
        spoken = []
        old = (n.VOICE_ON, n.PIDFILE, n.narrate)
        n.VOICE_ON = vo.name; n.PIDFILE = tempfile.mktemp()
        n.narrate = lambda text, timeout=120: spoken.append(text) or True
        try:
            with open(tp, 'w') as f:
                f.write(line({'type': 'assistant', 'isSidechain': False,
                              'message': {'stop_reason': 'tool_use', 'content': [
                                  {'type': 'thinking', 'thinking': 'Let me inspect the disk usage first.'},
                                  {'type': 'tool_use', 'name': 'Bash', 'input': {'description': 'Scan home'}}]}}) + '\n')
            th = threading.Thread(target=n.run, args=(tp, 0), daemon=True); th.start()
            for _ in range(40):
                if spoken: break
                time.sleep(0.05)
            with open(tp, 'a') as f:
                f.write(line({'type': 'assistant', 'isSidechain': False,
                              'message': {'stop_reason': 'end_turn', 'content': [
                                  {'type': 'text', 'text': 'Final.'}]}}) + '\n')
            th.join(timeout=2)
            self.assertFalse(th.is_alive())
        finally:
            n.VOICE_ON, n.PIDFILE, n.narrate = old
            try: os.unlink(tp)
            except OSError: pass
            try: os.unlink(vo.name)
            except OSError: pass
        self.assertEqual(len(spoken), 1)
        self.assertIn("I'm thinking:", spoken[0])
        self.assertIn('disk usage', spoken[0])
        self.assertIn("I'll keep going and update you", spoken[0])
        self.assertNotIn("I'm on it", spoken[0])

if __name__ == '__main__':
    unittest.main(verbosity=2)
