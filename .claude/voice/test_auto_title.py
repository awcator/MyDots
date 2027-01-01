#!/usr/bin/env python3
"""Unit tests for auto_title (stdlib only)."""

import io
import json
import os
import tempfile
import unittest
from unittest import mock

import auto_title as at


class AutoTitleTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.state_dir = os.path.join(self.root, "state")
        os.makedirs(self.state_dir)
        self.tp = os.path.join(self.root, "transcript.jsonl")
        self.sid = "sid-123"
        patches = [
            mock.patch.object(at, "D", self.state_dir),
            mock.patch.object(at, "STATE_FILE", os.path.join(self.state_dir, "title-state.json")),
            mock.patch.object(at, "LOCK_FILE", os.path.join(self.state_dir, "title-state.lock")),
            mock.patch.object(at, "META_FILE", os.path.join(self.state_dir, "meta.log")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def write_transcript(self, records):
        with open(self.tp, "w", encoding="utf-8") as f:
            for rec in records:
                f.write(json.dumps(rec) + "\n")

    def hook(self, prompt="", **extra):
        data = {
            "session_id": self.sid,
            "transcript_path": self.tp,
            "hook_event_name": "UserPromptSubmit",
            "prompt": prompt,
        }
        data.update(extra)
        return json.dumps(data)

    def run_hook(self, hook_json):
        out = io.StringIO()
        rc = at.main(io.StringIO(hook_json), out)
        return rc, out.getvalue()

    def test_build_digest_filters_tool_results_and_system_reminders(self):
        users = [
            "<system-reminder>secret</system-reminder> Build a voice pipeline with Higgs TTS.",
            "[Request interrupted by user]",
            "Add session auto rename via hooks.",
        ]
        assistants = ["Implemented the Stop hook and tests. " + "x" * 500]
        digest = at.build_digest(users, assistants)
        self.assertIn("voice pipeline with Higgs TTS", digest)
        self.assertIn("auto rename via hooks", digest)
        self.assertNotIn("secret", digest)
        self.assertNotIn("[Request interrupted by user]", digest)
        self.assertLess(len(digest), 500)

    def test_build_digest_keeps_head_and_tail_of_long_conversation(self):
        users = [f"topic number {i}" for i in range(100)]
        digest = at.build_digest(users, [])
        self.assertIn("topic number 0", digest)
        self.assertIn("topic number 99", digest)
        self.assertIn("earlier messages omitted", digest)

    def test_sanitize_title(self):
        self.assertEqual(at.sanitize_title('  "Voice Pipeline: Higgs & Hooks."  '), "Voice Pipeline: Higgs & Hooks")
        self.assertEqual(at.sanitize_title("Title: Local TTS Setup\nmore"), "Local TTS Setup")
        self.assertEqual(at.sanitize_title("   "), "")
        self.assertLessEqual(len(at.sanitize_title("word " * 40)), 60)

    def test_should_run_throttle(self):
        self.assertFalse(at.should_run(None, 1, 1000))
        self.assertTrue(at.should_run(None, 2, 1000))
        entry = {"count": 5, "ts": 1000}
        self.assertFalse(at.should_run(entry, 7, 1001))
        self.assertFalse(at.should_run(entry, 8, 1001))
        self.assertTrue(at.should_run(entry, 8, 1000 + at.MIN_INTERVAL_S + 1))

    def test_outputs_hook_specific_output_and_updates_state(self):
        self.write_transcript([
            {"type": "user", "message": {"content": "First prompt about bread"}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Bread reply"}]}},
            {"type": "ai-title", "aiTitle": "Old title"},
        ])
        with mock.patch.object(at, "call_llm", return_value="Sourdough Baking Guide") as llm:
            rc, out = self.run_hook(self.hook(prompt="Second prompt about starter"))
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertEqual(payload["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertEqual(payload["hookSpecificOutput"]["sessionTitle"], "Sourdough Baking Guide")
        self.assertEqual(llm.call_count, 1)
        digest_arg = llm.call_args[0][1]
        self.assertIn("Second prompt about starter", digest_arg)
        state = json.load(open(at.STATE_FILE))
        self.assertEqual(state[self.sid]["count"], 2)
        self.assertEqual(state[self.sid]["title"], "Sourdough Baking Guide")

    def test_no_output_when_title_unchanged(self):
        self.write_transcript([
            {"type": "user", "message": {"content": "one"}},
            {"type": "user", "message": {"content": "two"}},
            {"type": "custom-title", "customTitle": "Same Title"},
        ])
        with open(at.STATE_FILE, "w") as f:
            json.dump({self.sid: {"count": 0, "ts": 0, "title": "Same Title"}}, f)
        with mock.patch.object(at, "call_llm", return_value="Same Title") as llm:
            _, out = self.run_hook(self.hook(prompt="three"))
        self.assertEqual(out, "")
        self.assertEqual(llm.call_count, 1)
        state = json.load(open(at.STATE_FILE))
        self.assertEqual(state[self.sid]["count"], 3)

    def test_respects_user_custom_title(self):
        self.write_transcript([
            {"type": "user", "message": {"content": "one"}},
            {"type": "user", "message": {"content": "two"}},
            {"type": "custom-title", "customTitle": "My Manual Name"},
        ])
        with mock.patch.object(at, "call_llm") as llm:
            _, out = self.run_hook(self.hook(prompt="three"))
        self.assertEqual(out, "")
        self.assertEqual(llm.call_count, 0)

    def test_allows_updating_own_hook_title(self):
        self.write_transcript([
            {"type": "user", "message": {"content": "one"}},
            {"type": "user", "message": {"content": "two"}},
            {"type": "custom-title", "customTitle": "Old Hook Title"},
        ])
        with open(at.STATE_FILE, "w") as f:
            json.dump({self.sid: {"count": 0, "ts": 0, "title": "Old Hook Title"}}, f)
        with mock.patch.object(at, "call_llm", return_value="New Hook Title"):
            _, out = self.run_hook(self.hook(prompt="three"))
        payload = json.loads(out)
        self.assertEqual(payload["hookSpecificOutput"]["sessionTitle"], "New Hook Title")

    def test_silent_on_llm_error_and_backs_off(self):
        self.write_transcript([
            {"type": "user", "message": {"content": "one"}},
            {"type": "user", "message": {"content": "two"}},
        ])
        with mock.patch.object(at, "call_llm", side_effect=OSError("down")) as llm:
            rc, out = self.run_hook(self.hook(prompt="three"))
            self.assertEqual(llm.call_count, 1)
            rc2, out2 = self.run_hook(self.hook(prompt="four"))
        self.assertEqual((rc, out, rc2, out2), (0, "", 0, ""))
        self.assertEqual(llm.call_count, 1)  # backed off, not retried immediately
        state = json.load(open(at.STATE_FILE))
        self.assertGreater(state[self.sid]["ts"], 0)


if __name__ == "__main__":
    unittest.main()
