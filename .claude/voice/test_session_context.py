#!/usr/bin/env python3
"""Unit tests for session_context (stdlib only)."""

import io
import json
import os
import tempfile
import time
import unittest
from unittest import mock

import session_context as sc


class SessionContextTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.projects = os.path.join(self.root, "projects")
        os.makedirs(self.projects)

        env_patch = mock.patch.dict(os.environ, {}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop("CLAUDE_VOICE_MULTI_SESSION_WINDOW", None)
        os.environ.pop("CLAUDE_VOICE_SESSION_PREFIX", None)

    def make_file(self, path, content="", mtime=None):
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        mode = "wb" if isinstance(content, bytes) else "w"
        kwargs = {} if isinstance(content, bytes) else {"encoding": "utf-8"}
        with open(path, mode, **kwargs) as handle:
            handle.write(content)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def make_session(self, session_id, project="-tmp-MyProject", mtime=None, lines=()):
        path = os.path.join(self.projects, project, session_id + ".jsonl")
        content = "".join(
            line if isinstance(line, str) else json.dumps(line) + "\n"
            for line in lines
        )
        return self.make_file(path, content, mtime=mtime)

    # --- read_title -----------------------------------------------------

    def test_read_title_latest_wins_and_malformed_lines_are_ignored(self):
        path = self.make_file(
            os.path.join(self.root, "transcript.jsonl"),
            "\n".join(
                [
                    json.dumps({"type": "user", "message": "hello"}),
                    json.dumps({"type": "ai-title", "aiTitle": "First title"}),
                    "{not valid json",
                    json.dumps({"type": "ai-title", "aiTitle": "Second title"}),
                    json.dumps({"type": "ai-title", "aiTitle": 123}),
                    json.dumps({"type": "ai-title", "aiTitle": "   "}),
                    json.dumps({"type": "ai-title", "aiTitle": "Latest title"}),
                ]
            )
            + "\n",
        )
        self.assertEqual(sc.read_title(path), "Latest title")

    def test_read_title_handles_no_trailing_newline_and_bad_utf8(self):
        first = json.dumps({"type": "ai-title", "aiTitle": "Tiny ASR model"}).encode()
        path = self.make_file(
            os.path.join(self.root, "transcript.jsonl"),
            b"\xff\xfe broken bytes\n" + first,
        )
        self.assertEqual(sc.read_title(path), "Tiny ASR model")

    def test_read_title_scans_across_chunks_and_falls_back_to_full_scan(self):
        long_line = json.dumps({"type": "user", "message": "x" * (sc.CHUNK_SIZE * 2 + 13)})
        header = json.dumps({"type": "ai-title", "aiTitle": "Early title"})
        later = json.dumps({"type": "ai-title", "aiTitle": "Late title"})

        # Title before a multi-chunk line: reverse scan must continue to the start.
        early_path = self.make_file(
            os.path.join(self.root, "early.jsonl"),
            "\n".join([header, long_line, json.dumps({"type": "user", "message": "ok"})]) + "\n",
        )
        self.assertEqual(sc.read_title(early_path), "Early title")

        # Latest title after a multi-chunk line: must read from the tail first.
        late_path = self.make_file(
            os.path.join(self.root, "late.jsonl"),
            "\n".join([header, long_line, later]) + "\n",
        )
        self.assertEqual(sc.read_title(late_path), "Late title")

    def test_read_title_missing_or_directory_returns_none(self):
        self.assertIsNone(sc.read_title(os.path.join(self.root, "missing.jsonl")))
        self.assertIsNone(sc.read_title(self.root))
        self.assertIsNone(sc.read_title(None))

    def test_read_title_no_title_returns_none(self):
        path = self.make_file(
            os.path.join(self.root, "plain.jsonl"),
            json.dumps({"type": "user", "message": "hi"}) + "\n",
        )
        self.assertIsNone(sc.read_title(path))

    def test_read_title_uses_latest_custom_title_over_ai_title(self):
        path = self.make_file(
            os.path.join(self.root, "transcript.jsonl"),
            "\n".join(
                [
                    json.dumps({"type": "ai-title", "aiTitle": "AI title"}),
                    json.dumps({"type": "custom-title", "customTitle": "Hook title"}),
                    json.dumps({"type": "ai-title", "aiTitle": "Newer AI title"}),
                    json.dumps({"type": "custom-title", "customTitle": "Renamed"}),
                ]
            )
            + "\n",
        )
        self.assertEqual(sc.read_title(path), "Renamed")
        self.assertEqual(sc.read_custom_title(path), "Renamed")

    def test_read_title_custom_title_wins_even_before_newer_ai_title(self):
        path = self.make_file(
            os.path.join(self.root, "transcript.jsonl"),
            "\n".join(
                [
                    json.dumps({"type": "custom-title", "customTitle": "User Rename"}),
                    json.dumps({"type": "ai-title", "aiTitle": "Newer AI title"}),
                ]
            )
            + "\n",
        )
        self.assertEqual(sc.read_title(path), "User Rename")

    # --- find_transcript ------------------------------------------------

    def test_find_transcript_searches_project_dirs_and_skips_subagents(self):
        target = self.make_session("abc-123", project="-tmp-one")
        self.make_session("abc-123", project="-tmp-two")
        self.make_file(
            os.path.join(self.projects, "subagents", "sub-session.jsonl"),
            "{}\n",
        )
        self.make_file(
            os.path.join(self.projects, "-tmp-one", "abc-123", "subagents", "agent.jsonl"),
            "{}\n",
        )

        found = sc.find_transcript("abc-123", self.projects)
        self.assertEqual(found, target)
        self.assertIsNotNone(found)
        self.assertTrue(os.path.isfile(found))
        self.assertNotIn(os.sep + "subagents" + os.sep, found)
        self.assertIsNone(sc.find_transcript("sub-session", self.projects))
        self.assertIsNone(sc.find_transcript("agent", self.projects))

    def test_find_transcript_missing_and_unsafe_ids(self):
        self.assertIsNone(sc.find_transcript("nope", self.projects))
        self.assertIsNone(sc.find_transcript("abc", os.path.join(self.root, "missing")))
        self.assertIsNone(sc.find_transcript("../abc", self.projects))
        self.assertIsNone(sc.find_transcript("", self.projects))
        self.assertIsNone(sc.find_transcript(None, self.projects))

    # --- active_session_count ------------------------------------------

    def test_active_session_count_window_subagents_and_non_jsonl(self):
        now = 10_000.0
        recent = now - 50
        old = now - 2_000
        self.make_session("recent-a", project="-p1", mtime=recent)
        self.make_session("recent-b", project="-p2", mtime=recent)
        self.make_session("old-c", project="-p1", mtime=old)
        self.make_file(
            os.path.join(self.projects, "-p1", "recent-a", "subagents", "agent.jsonl"),
            "{}\n",
            mtime=recent,
        )
        self.make_file(
            os.path.join(self.projects, "subagents", "nested.jsonl"),
            "{}\n",
            mtime=recent,
        )
        self.make_file(
            os.path.join(self.projects, "-p1", "notes.txt"),
            "hi\n",
            mtime=recent,
        )

        with mock.patch("session_context.time.time", return_value=now):
            self.assertEqual(sc.active_session_count(900, self.projects), 2)
            self.assertEqual(sc.active_session_count(3_000, self.projects), 3)

    def test_active_session_count_env_override_and_missing_dir(self):
        now = 20_000.0
        self.make_session("sess", project="-p", mtime=now - 500)
        with mock.patch("session_context.time.time", return_value=now):
            self.assertEqual(sc.active_session_count(100, self.projects), 0)
            os.environ["CLAUDE_VOICE_MULTI_SESSION_WINDOW"] = "600"
            self.assertEqual(sc.active_session_count(100, self.projects), 1)

        self.assertEqual(
            sc.active_session_count(900, os.path.join(self.root, "missing")), 0
        )

    # --- session_info ---------------------------------------------------

    def test_session_info_title_and_basic_fields(self):
        tp = self.make_session(
            "abcdef123456",
            project="-home-me-MyDots",
            lines=[
                {"type": "ai-title", "aiTitle": "Old title"},
                {"type": "ai-title", "aiTitle": "Tiny ASR model speed and accuracy"},
            ],
        )
        self.make_session("other-session", project="-home-me-MyDots")

        info = sc.session_info(
            transcript_path=tp,
            session_id="abcdef123456",
            cwd="/home/me/MyDots",
            projects_dir=self.projects,
        )
        self.assertEqual(
            set(info),
            {"session_id", "transcript_path", "title", "project", "active_count"},
        )
        self.assertEqual(info["session_id"], "abcdef123456")
        self.assertEqual(info["transcript_path"], tp)
        self.assertEqual(info["title"], "Tiny ASR model speed and accuracy")
        self.assertEqual(info["project"], "MyDots")
        self.assertEqual(info["active_count"], 2)

    def test_session_info_project_fallbacks(self):
        no_title = self.make_session("encoding123", project="-home-me-MyDots")
        info = sc.session_info(
            transcript_path=no_title, session_id="encoding123", projects_dir=self.projects
        )
        self.assertEqual(info["project"], "MyDots")
        self.assertEqual(info["title"], "MyDots")

        transcript = self.make_file(os.path.join(self.root, "loose", "raw.jsonl"), "{}\n")
        info = sc.session_info(
            transcript_path=transcript,
            session_id="cwd123456",
            cwd="/home/me/My-Project/",
            projects_dir=self.projects,
        )
        self.assertEqual(info["project"], "My-Project")
        self.assertEqual(info["title"], "My-Project")

    def test_session_info_short_id_fallback_and_transcript_lookup(self):
        info = sc.session_info(
            session_id="abcdef987654",
            projects_dir=os.path.join(self.root, "empty-projects"),
        )
        self.assertIsNone(info["transcript_path"])
        self.assertEqual(info["title"], "session abcdef")
        self.assertIsNone(info["project"])
        self.assertEqual(info["active_count"], 0)

        tp = self.make_session(
            "lookup123456",
            project="-tmp-Lookup",
            lines=[{"type": "ai-title", "aiTitle": "Looked up"}],
        )
        info = sc.session_info(session_id="lookup123456", projects_dir=self.projects)
        self.assertEqual(info["transcript_path"], tp)
        self.assertEqual(info["title"], "Looked up")

    def test_session_info_derives_session_id_from_transcript_name(self):
        tp = self.make_session(
            "derived999",
            project="-tmp-Derived",
            lines=[{"type": "ai-title", "aiTitle": "Derived"}],
        )
        info = sc.session_info(transcript_path=tp, projects_dir=self.projects)
        self.assertEqual(info["session_id"], "derived999")
        self.assertEqual(info["title"], "Derived")
        self.assertEqual(info["project"], "Derived")

    # --- session_prefix -------------------------------------------------

    def test_session_prefix_multi_session_default_template(self):
        tp = self.make_session(
            "prefix111111",
            project="-home-me-MyDots",
            lines=[{"type": "ai-title", "aiTitle": "Tiny ASR model speed and accuracy"}],
        )
        self.make_session("prefix222222", project="-home-me-Other")

        prefix = sc.session_prefix(
            transcript_path=tp,
            session_id="prefix111111",
            cwd="/home/me/MyDots",
            projects_dir=self.projects,
        )
        self.assertEqual(prefix, "From session: Tiny ASR model speed and accuracy. ")

    def test_session_prefix_single_or_zero_sessions_is_empty(self):
        tp = self.make_session(
            "only111111",
            project="-tmp-Solo",
            lines=[{"type": "ai-title", "aiTitle": "Only one"}],
        )
        old_time = time.time() - 10_000
        self.make_session("old222222", project="-tmp-Solo", mtime=old_time)

        self.assertEqual(
            sc.session_prefix(transcript_path=tp, projects_dir=self.projects), ""
        )
        self.assertEqual(
            sc.session_prefix(
                session_id="only111111",
                projects_dir=os.path.join(self.root, "missing-projects"),
            ),
            "",
        )

    def test_session_prefix_template_env_and_invalid_template_fallback(self):
        tp = self.make_session(
            "tmpl111111",
            project="-tmp-Template",
            lines=[{"type": "ai-title", "aiTitle": "Spoken title"}],
        )
        self.make_session("tmpl222222", project="-tmp-Template")

        os.environ["CLAUDE_VOICE_SESSION_PREFIX"] = "Reply from {title}: "
        self.assertEqual(
            sc.session_prefix(transcript_path=tp, projects_dir=self.projects),
            "Reply from Spoken title: ",
        )

        os.environ["CLAUDE_VOICE_SESSION_PREFIX"] = "Broken {nope}: "
        self.assertEqual(
            sc.session_prefix(transcript_path=tp, projects_dir=self.projects),
            "From session: Spoken title. ",
        )

    def test_session_prefix_falls_back_to_project_or_short_id(self):
        tp = self.make_session("fallback111", project="-tmp-Fallback")
        self.make_session("fallback222", project="-tmp-Fallback")
        self.assertEqual(
            sc.session_prefix(
                transcript_path=tp, cwd="/home/me/CoolProject", projects_dir=self.projects
            ),
            "From session: CoolProject. ",
        )
        self.assertEqual(
            sc.session_prefix(
                session_id="fallback111", projects_dir=self.projects
            ),
            "From session: Fallback. ",
        )
        self.assertEqual(
            sc.session_prefix(
                session_id="abcdef123456", projects_dir=self.projects
            ),
            "From session: session abcdef. ",
        )
        self.assertEqual(
            sc.session_prefix(
                session_id="abcdef123456",
                projects_dir=os.path.join(self.root, "empty-projects"),
            ),
            "",
        )

    # --- CLI ------------------------------------------------------------

    def _setup_cli_home(self):
        home = os.path.join(self.root, "home")
        projects = os.path.join(home, ".claude", "projects")
        os.makedirs(projects)
        os.environ["HOME"] = home
        return home, projects

    def test_cli_prefix_and_info(self):
        home, projects = self._setup_cli_home()
        tp = os.path.join(projects, "-tmp-CliProject", "clisession.jsonl")
        self.make_file(
            tp,
            json.dumps({"type": "ai-title", "aiTitle": "CLI title"}) + "\n",
        )
        self.make_file(
            os.path.join(projects, "-tmp-CliProject", "second.jsonl"),
            "{}\n",
        )
        hook = json.dumps(
            {
                "session_id": "clisession",
                "transcript_path": tp,
                "cwd": "/tmp/CliProject",
            }
        )

        out = io.StringIO()
        rc = sc.main(["prefix"], stdin=io.StringIO(hook), stdout=out)
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), "From session: CLI title. \n")

        out = io.StringIO()
        rc = sc.main(["info"], stdin=io.StringIO(hook), stdout=out)
        self.assertEqual(rc, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["session_id"], "clisession")
        self.assertEqual(payload["transcript_path"], tp)
        self.assertEqual(payload["title"], "CLI title")
        self.assertEqual(payload["project"], "CliProject")
        self.assertEqual(payload["active_count"], 2)

    def test_cli_prefix_single_session_is_silent_exit_zero(self):
        _, projects = self._setup_cli_home()
        tp = os.path.join(projects, "-tmp-CliProject", "single.jsonl")
        self.make_file(tp, "{}\n")
        hook = json.dumps({"session_id": "single", "transcript_path": tp})

        out = io.StringIO()
        rc = sc.main(["prefix"], stdin=io.StringIO(hook), stdout=out)
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), "")

        out = io.StringIO()
        rc = sc.main(["prefix"], stdin=io.StringIO("not json"), stdout=out)
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
