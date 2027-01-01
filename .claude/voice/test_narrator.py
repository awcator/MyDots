#!/usr/bin/env python3
"""Unit tests for narrator.py (prompt acks, session prefixes, periodic updates)."""
import base64
import importlib.util
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('narrator', HERE / 'narrator.py')
n = importlib.util.module_from_spec(spec)
spec.loader.exec_module(n)
import phrases as P


def line(d):
    return json.dumps(d)


class NarratorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._old = (n.D, n.HISTORY, n.VOICE_ON, n.VOICE_SPEAKING, n.STATE_FILE, n.PIDFILE, n.INTERVAL, n.LOOP_SLEEP)
        n.D = self.tmp
        n.HISTORY = os.path.join(self.tmp, 'phrases.txt')
        n.VOICE_ON = os.path.join(self.tmp, 'voice-on')
        n.VOICE_SPEAKING = os.path.join(self.tmp, 'speaking')
        n.STATE_FILE = os.path.join(self.tmp, 'state')
        n.PIDFILE = os.path.join(self.tmp, 'narrator.pid')
        n.INTERVAL = 0.05
        n.LOOP_SLEEP = 0.02

    def tearDown(self):
        n.D, n.HISTORY, n.VOICE_ON, n.VOICE_SPEAKING, n.STATE_FILE, n.PIDFILE, n.INTERVAL, n.LOOP_SLEEP = self._old

    def test_classify_contexts(self):
        self.assertEqual(n.classify('What is the largest folder?'), 'question')
        self.assertEqual(n.classify('Can you fix this bug'), 'action')
        self.assertEqual(n.classify('thanks!'), 'thanks')
        self.assertEqual(n.classify('hello there'), 'general')
        self.assertEqual(n.classify('word ' * 60), 'long')

    def test_pick_ack_long_uses_long_pool(self):
        p = n.pick_ack('Please do this very long task. ' * 20, [])
        self.assertIn(p, P.PROMPT_ACKS['long'])

    def test_pick_ack_avoids_recent_history(self):
        hist = list(P.PROMPT_ACKS['action'])
        p = n.pick_ack('fix the build', hist)
        self.assertIn(p, P.PROMPT_ACKS['action'])  # pool exhausted -> resets

    def test_no_repeat_across_prompts(self):
        seen = []
        for _ in range(10):
            p = n.pick_ack('please fix the bug now', seen)
            self.assertNotIn(p, seen)
            seen.append(p)

    def test_summarize_thinking_two_sentences(self):
        longt = 'First sentence here. Second sentence here. Third sentence should drop.'
        self.assertEqual(n.summarize_thinking(longt), 'First sentence here. Second sentence here.')
        self.assertEqual(n.summarize_thinking(longt, max_sentences=3), longt)

    def test_hook_start_voice_off_returns_none(self):
        self.assertIsNone(n.hook_start(stdin_text='{"prompt":"fix it"}', spawn=False))

    def test_hook_start_prefix_and_history(self):
        open(n.VOICE_ON, 'w').close()
        fd, tp = tempfile.mkstemp(suffix='.jsonl'); os.close(fd)
        old_sp = n.session_prefix
        n.session_prefix = lambda **kw: 'From session: Test Topic. '
        try:
            payload = json.dumps({'prompt': 'whoa ' * 80, 'transcript_path': tp, 'session_id': 'sid-1', 'cwd': '/tmp/x'})
            spoken = n.hook_start(stdin_text=payload, spawn=False)
        finally:
            n.session_prefix = old_sp
            os.unlink(tp)
        self.assertTrue(spoken.startswith('From session: Test Topic. '))
        self.assertTrue(any(p in spoken for p in P.PROMPT_ACKS['long']))
        self.assertEqual(len(n.load_history()), 1)

    def test_run_ack_and_periodic_thinking_update(self):
        open(n.VOICE_ON, 'w').close()
        fd, tp = tempfile.mkstemp(suffix='.jsonl'); os.close(fd)
        spoken = []
        old_speak = n.speak_text
        n.speak_text = lambda text, timeout=120: (spoken.append(text), True)[1]
        try:
            with open(tp, 'w') as f:
                f.write(line({'type': 'assistant', 'isSidechain': False,
                              'message': {'stop_reason': 'tool_use', 'content': [
                                  {'type': 'thinking', 'thinking': 'Checking the disk usage first.'},
                                  {'type': 'tool_use', 'name': 'Bash', 'input': {'description': 'Scan home'}}]}}) + '\n')
            ack = base64.b64encode(b'On it.').decode()
            pre = base64.b64encode(b'From session: Demo. ').decode()
            th = threading.Thread(target=n.run, args=(tp, 0, ack, pre), daemon=True)
            th.start()
            for _ in range(100):
                if len(spoken) >= 2: break
                time.sleep(0.02)
            with open(tp, 'a') as f:
                f.write(line({'type': 'assistant', 'isSidechain': False,
                              'message': {'stop_reason': 'end_turn', 'content': [
                                  {'type': 'text', 'text': 'Final reply.'}]}}) + '\n')
            th.join(timeout=2)
            self.assertFalse(th.is_alive())
        finally:
            n.speak_text = old_speak
            try: os.unlink(tp)
            except OSError: pass
        self.assertEqual(spoken[0], 'From session: Demo. On it.')
        self.assertTrue(any('Checking the disk usage first.' in s for s in spoken[1:]))
        self.assertFalse(any('Final reply' in s for s in spoken))


if __name__ == '__main__':
    unittest.main(verbosity=2)
