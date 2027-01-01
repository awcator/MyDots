#!/usr/bin/env python3
"""Unit tests for narrator.py (varied prompt acknowledgement, no repeated phrases)."""
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('narrator', HERE / 'narrator.py')
n = importlib.util.module_from_spec(spec)
spec.loader.exec_module(n)


class NarratorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._old = (n.D, n.HISTORY, n.VOICE_ON)
        n.D = self.tmp
        n.HISTORY = os.path.join(self.tmp, 'phrases.txt')
        n.VOICE_ON = os.path.join(self.tmp, 'voice-on')

    def tearDown(self):
        n.D, n.HISTORY, n.VOICE_ON = self._old

    def test_classify_contexts(self):
        self.assertEqual(n.classify('What is the largest folder?'), 'question')
        self.assertEqual(n.classify('Can you fix this bug'), 'action')
        self.assertEqual(n.classify('thanks!'), 'thanks')
        self.assertEqual(n.classify('hello there'), 'general')
        self.assertEqual(n.classify('word ' * 60), 'long')

    def test_pick_phrase_avoids_history(self):
        # choose from a pool when every option except one is in history
        full = n.ACTIONS[0]
        hist = [p for p in n.ACTIONS if p != full]
        self.assertEqual(n.pick_phrase('fix the build', hist), full)

    def test_pick_phrase_never_repeats_recent(self):
        hist = []
        for _ in range(10):
            p = n.pick_phrase('please fix this bug now', hist)
            self.assertNotIn(p, hist)
            hist.append(p)
            if len(set(hist)) < len(hist):
                self.fail('repeated phrase too soon')

    def test_pick_phrase_resets_when_pool_exhausted(self):
        hist = list(n.QUESTIONS)
        p = n.pick_phrase('Why did this happen?', hist)
        self.assertIn(p, n.QUESTIONS)

    def test_hook_start_voice_off_returns_none(self):
        self.assertIsNone(n.hook_start(stdin_text='{"prompt":"fix it"}', spawn=False))

    def test_hook_start_saves_history_and_varies(self):
        open(n.VOICE_ON, 'w').close()
        seen = []
        for _ in range(6):
            p = n.hook_start(stdin_text='{"prompt":"please fix the bug"}', spawn=False)
            seen.append(p)
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(len(n.load_history()), 6)


if __name__ == '__main__':
    unittest.main(verbosity=2)
