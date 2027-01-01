#!/usr/bin/env python3
"""Unit tests for higgs-tts.py (pure logic: mood/emoji/kitty keywords, sfx, pauses, tags)."""
import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('higgs_tts', HERE / 'higgs-tts.py')
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)


class MoodTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(delete=False)
        self.tmp.close()
        self._orig = h.PROMPT_START
        h.PROMPT_START = self.tmp.name
        self.set_elapsed(5)

    def tearDown(self):
        h.PROMPT_START = self._orig
        try:
            os.unlink(self.tmp.name)
        except OSError:
            pass

    def set_elapsed(self, seconds):
        t = time.time() - seconds
        os.utime(self.tmp.name, (t, t))

    def mood(self, text):
        return h.choose_mood(text)[0]

    def test_default_is_contentment(self):
        self.assertEqual(self.mood('Normal quick reply with nothing special.'), 'contentment')
        self.assertEqual(h.choose_mood('Normal quick reply.')[2], 'neutral')

    def test_celebration_emoji_beats_success_words(self):
        emo, tag, pace = h.choose_mood('All done! Everything is fixed and working now. 🎉')
        self.assertEqual(emo, 'elation')
        self.assertIn('<|emotion:elation|>', tag)
        self.assertEqual(pace, 'energetic')

    def test_apology_with_crying_emoji_is_sad_slow(self):
        emo, tag, pace = h.choose_mood('Sorry, that failed and broke. I could not finish the task. 😢')
        self.assertEqual(emo, 'sadness')
        self.assertIn('<|prosody:speed_slow|>', tag)
        self.assertEqual(pace, 'slow')

    def test_error_keyword_contemplation(self):
        emo, tag, pace = h.choose_mood('Error: connection refused. The command failed with exit code 1.')
        self.assertEqual(emo, 'contemplation')
        self.assertEqual(pace, 'slow')

    def test_success_emoji_pride(self):
        emo, tag, pace = h.choose_mood('Success! Build passed and deployed cleanly. ✅')
        self.assertEqual(emo, 'pride')

    def test_warning_emoji_determination(self):
        emo, tag, pace = h.choose_mood('Warning! Be very careful, this is dangerous ⚠️')
        self.assertEqual(emo, 'determination')

    def test_amusement_emoji(self):
        self.assertEqual(self.mood('Haha that was hilarious 😂'), 'amusement')

    def test_anger_emoji(self):
        self.assertEqual(self.mood('I am so angry 😡 that this keeps happening.'), 'anger')

    def test_affection_emoji_or_word(self):
        self.assertEqual(self.mood('I love it ❤️ thank you so much!'), 'affection')

    def test_thinking_emoji_contemplation(self):
        self.assertEqual(self.mood('Hmm, let me think about that 🤔'), 'contemplation')

    def test_kitty_green_success_words(self):
        # borrowed from kitty auto_marker S regex
        self.assertIn(self.mood('Build passed, deployment succeeded and everything is online.'), ('pride', 'elation'))

    def test_kitty_yellow_status_loading(self):
        self.assertEqual(self.mood('Loading the model and processing your request now.'), 'contemplation')

    def test_generic_kitty_words_do_not_false_trigger(self):
        # 'up', 'task', 'status', 'request', 'log' are kitty markers but not mood signals alone
        self.assertEqual(self.mood('That is a task with a request and some log status.'), 'contentment')

    def test_long_task_success_is_relief_or_pride(self):
        self.set_elapsed(5 * 60)
        emo, tag, pace = h.choose_mood('Okay, it works now.')
        self.assertEqual(emo, 'relief')
        self.assertIn('speed_slow', tag)
        self.set_elapsed(20 * 60)
        emo, tag, pace = h.choose_mood('Finished the work, everything is fixed and ready.')
        self.assertEqual(emo, 'pride')
        self.assertIn('expressive_high', tag)

    def test_unknown_emotion_does_not_crash(self):
        for t in ['', '...', '12345', '???', '🎉', '😭']:
            h.choose_mood(t)


class DecorateTests(unittest.TestCase):
    def test_whisper_style_on_secret_sentence_only(self):
        text = 'Keep this secret between us. Shh, do not tell anyone. The weather is nice today.'
        out = h.decorate_text(text, 'contentment', 0)
        sents = out.split('. ')
        self.assertTrue(sents[0].startswith('<|style:whispering|>'))
        self.assertTrue(sents[1].startswith('<|style:whispering|>'))
        self.assertFalse(sents[2].startswith('<|style:whispering|>'))

    def test_sigh_for_shame(self):
        out = h.decorate_text('Sorry, that is my fault.', 'shame', 0)
        self.assertTrue(out.startswith('<|sfx:sigh|>Ahh, '))

    def test_sniff_for_cry_emoji(self):
        out = h.decorate_text('I do not want to leave. 😢', 'sadness', 0)
        self.assertTrue(out.startswith('<|sfx:sniff|>Sff, '))

    def test_cough_for_warning(self):
        out = h.decorate_text('Warning! Be careful here. ⚠️', 'determination', 0)
        self.assertTrue(out.startswith('<|sfx:cough|>Ahem, '))

    def test_laughter_for_funny(self):
        out = h.decorate_text('That was funny 😂', 'amusement', 0)
        self.assertTrue(out.startswith('<|sfx:laughter|>Haha, '))

    def test_humming_and_sneeze_keywords(self):
        out = h.decorate_text('Bless you, that sneeze was loud.', 'contentment', 0)
        self.assertTrue(out.startswith('<|sfx:sneeze|>Achoo, '))
        out = h.decorate_text('What a lovely song, let us hum it.', 'contentment', 0)
        self.assertTrue(out.startswith('<|sfx:humming|>Hmm, '))

    def test_existing_tag_not_double_sfx(self):
        out = h.decorate_text('<|sfx:cough|>Ahem, hello.', 'shame', 0)
        self.assertEqual(out, '<|sfx:cough|>Ahem, hello.')


class PauseSplitTests(unittest.TestCase):
    LONG1 = 'This is the first sentence and it is definitely quite long enough to trigger a pause.'
    LONG2 = 'This is the second sentence and it is also long enough to hear a clear pause.'
    SHORT1 = 'Hi there.'
    SHORT2 = 'All good.'

    def test_neutral_inserts_pause_between_long_sentences(self):
        chunks = h.split_text(self.LONG1 + ' ' + self.LONG2, pace='neutral')
        self.assertEqual(len(chunks), 1)
        self.assertIn('<|prosody:pause|>', chunks[0])

    def test_slow_uses_long_pause_between_long_sentences(self):
        chunks = h.split_text(self.LONG1 + ' ' + self.LONG2, pace='slow')
        self.assertIn('<|prosody:long_pause|>', chunks[0])

    def test_energetic_skips_pause_for_short_sentences(self):
        chunks = h.split_text(self.SHORT1 + ' ' + self.SHORT2, pace='energetic')
        self.assertNotIn('<|prosody:pause|>', chunks[0])

    def test_energetic_long_sentences_get_pause(self):
        s1 = 'This sentence is intentionally very long so that it crosses the energetic pause threshold of seventy characters.'
        s2 = 'This second sentence is also intentionally very long so that it clearly crosses the same seventy character threshold too.'
        chunks = h.split_text(s1 + ' ' + s2, pace='energetic')
        self.assertIn('<|prosody:pause|>', chunks[0])

    def test_chunk_size_respected_and_pause_kept(self):
        text = ' '.join([self.LONG1, self.LONG2] * 6)
        chunks = h.split_text(text, max_chars=200, pace='neutral')
        self.assertGreater(len(chunks), 1)
        for c in chunks:
            # allow some slack for tags; no chunk should be wildly over max
            self.assertLessEqual(len(c), 230)

    def test_hard_split_never_cuts_inside_tag(self):
        text = 'x ' * 100 + '<|emotion:pride|>' + ' y ' * 50
        chunks = h.split_text(text, max_chars=60, pace='neutral')
        joined = ''.join(chunks)
        self.assertIn('<|emotion:pride|>', joined)

    def test_mood_pace(self):
        self.assertEqual(h.mood_pace('<|emotion:shame|>'), 'slow')
        self.assertEqual(h.mood_pace('<|emotion:contemplation|>'), 'slow')
        self.assertEqual(h.mood_pace('<|emotion:elation|><|prosody:expressive_high|>'), 'energetic')
        self.assertEqual(h.mood_pace('<|emotion:contentment|>'), 'neutral')
        self.assertEqual(h.mood_pace(None), 'neutral')

    def test_silence_bytes_length(self):
        self.assertEqual(len(h.silence_bytes(0.4)), int(h.SR * 0.4) * 4)
        self.assertEqual(h.silence_bytes(0), b'')


class TagTranslationTests(unittest.TestCase):
    def test_wa_tags_translated_to_higgs(self):
        cases = {
            '[whispering]': '<|style:whispering|>',
            '[sigh]': '<|sfx:sigh|>Ahh, ',
            '[laugh]': '<|sfx:laughter|>Haha, ',
            '[crying]': '<|sfx:crying|>Boohoo, ',
            '[sniff]': '<|sfx:sniff|>Sff, ',
            '[cough]': '<|sfx:cough|>Ahem, ',
            '[clear throat]': '<|sfx:cough|>Ahem, ',
            '[surprised]': '<|emotion:surprise|>',
            '[happy]': '<|emotion:elation|>',
            '[angry]': '<|emotion:anger|>',
            '[fear]': '<|emotion:fear|>',
            '[sarcastic]': '<|emotion:bitterness|>',
            '[dramatic]': '<|prosody:expressive_high|>',
            '[shush]': '<|style:whispering|><|prosody:speed_slow|>',
        }
        for src, expected in cases.items():
            out = h.translate_tags('hello ' + src + ' world')
            self.assertIn(expected, out, src)
            self.assertNotIn(src, out, src)

    def test_unknown_text_untouched(self):
        self.assertEqual(h.translate_tags('just plain text'), 'just plain text')


class NormalizeTests(unittest.TestCase):
    def test_abbreviations(self):
        out = h.normalize_text('Use e.g. this, i.e. the best option, etc. vs. others.')
        self.assertIn('for example', out)
        self.assertIn('that is', out)
        self.assertIn('etcetera', out)
        self.assertIn('versus', out)
        self.assertNotIn('e.g.', out)

    def test_tilde_path(self):
        out = h.normalize_text('edit ~/.claude/voice/tts.sh now')
        self.assertEqual(out, 'edit home slash dot claude slash voice slash tts dot sh now')

    def test_absolute_path(self):
        out = h.normalize_text('run /home/awcator/project/file.py please')
        self.assertEqual(out, 'run home slash project slash file dot py please')

    def test_underscores_become_spaces(self):
        self.assertEqual(h.normalize_text('CLAUDE_VOICE_MAX_CHARS is 6000'), 'CLAUDE VOICE MAX CHARS is 6000')

    def test_url_not_mangled(self):
        self.assertEqual(h.normalize_text('see https://example.com/a/b today'), 'see https://example.com/a/b today')


    def test_shell_pipe_and_redirects_in_code_span(self):
        out = h.normalize_text('run `ls -la | grep foo >> out.txt` now')
        self.assertEqual(out, 'run ls dash l a pipe grep foo append to out dot txt now')

    def test_shell_flags_and_chmod_in_code_span(self):
        out = h.normalize_text('`git commit -m "fix" && chmod +x run.sh`')
        self.assertIn('dash m', out)
        self.assertIn('and then', out)
        self.assertIn('plus x', out)
        self.assertIn('run dot sh', out)

    def test_prose_operators_untouched(self):
        txt = 'Either A | B or C > D and X || Y stays as letters.'
        self.assertEqual(h.normalize_text(txt), txt)

    def test_prose_flags_untouched_outside_code(self):
        out = h.normalize_text('The --force flag is not in a code span.')
        self.assertEqual(out, 'The --force flag is not in a code span.')
        out2 = h.normalize_text('Use `--force` here.')
        self.assertEqual(out2, 'Use dash dash force here.')

    def test_env_vars_and_equals(self):
        out = h.normalize_text('CLAUDE_VOICE_MAX_CHARS=6000 $HOME')
        self.assertEqual(out, 'CLAUDE VOICE MAX CHARS equals 6000 dollar HOME')

    def test_filename_dots_and_hyphens(self):
        self.assertEqual(h.normalize_text('ggml-large-v3-turbo.bin'), 'ggml large v3 turbo dot bin')

    def test_higgs_tags_protected(self):
        self.assertEqual(h.normalize_text('<|emotion:pride|> test'), '<|emotion:pride|> test')


    def test_units_time(self):
        out = h.normalize_text('wait 10s, 100ms, 5 min, 2hr and 3h')
        self.assertEqual(out, 'wait 10 seconds, 100 milliseconds, 5 minutes, 2 hours and 3 hours')

    def test_units_decade_not_seconds(self):
        out = h.normalize_text('in the 1990s and the 90s, 10s later')
        self.assertIn('nineteen nineties', out)
        self.assertIn('the nineties', out)
        self.assertIn('10 seconds', out)

    def test_units_ambiguous_m_context(self):
        self.assertEqual(h.normalize_text('Wait 10m before continuing.'), 'Wait 10 minutes before continuing.')
        self.assertEqual(h.normalize_text('Use a 10m long cable.'), 'Use a 10 meters long cable.')
        self.assertEqual(h.normalize_text('The 10m value stays.'), 'The 10m value stays.')


    def test_units_m_clause_resolution(self):
        self.assertEqual(h.normalize_text('The wait is 10m and the cable is 10m.'),
                         'The wait is 10 minutes and the cable is 10 meters.')
        self.assertEqual(h.normalize_text('The timeout is 10m; the pole is 10m tall.'),
                         'The timeout is 10 minutes; the pole is 10 meters tall.')

    def test_units_m_money(self):
        self.assertEqual(h.normalize_text('We raised $10m and spent 10m dollars.'),
                         'We raised 10 million dollars and spent 10 million dollars.')

    def test_units_m_ambiguous_left_alone(self):
        self.assertEqual(h.normalize_text('10m alone'), '10m alone')
        self.assertEqual(h.normalize_text('The 10m long wait was strange.'), 'The 10m long wait was strange.')

    def test_units_data_and_frequency(self):
        out = h.normalize_text('Download 500MB at 100Mbps on 2.4GHz WiFi with 1GB RAM.')
        self.assertEqual(out, 'Download 500 megabytes at 100 megabits per second on 2.4 gigahertz WiFi with 1 gigabyte RAM.')

    def test_units_power(self):
        self.assertEqual(h.normalize_text('GPU draws 33.6 W at 930 MHz.'), 'GPU draws 33.6 watts at 930 megahertz.')
        self.assertEqual(h.normalize_text('The supply is 2 kW and 1.5 MW.'), 'The supply is 2 kilowatts and 1.5 megawatts.')
        self.assertEqual(h.normalize_text('1 watt and 5 watts'), '1 watt and 5 watts')

    def test_units_distance_mass_volume_temp_percent(self):
        out = h.normalize_text('Run 5km, weigh 250g of sugar, drink 500ml, 25°C, 50% done.')
        self.assertIn('5 kilometers', out)
        self.assertIn('250 grams', out)
        self.assertIn('500 milliliters', out)
        self.assertIn('25 degrees Celsius', out)
        self.assertIn('50 percent', out)

    def test_sms_not_milliseconds(self):
        self.assertEqual(h.normalize_text('3 SMS and 5ms latency'), '3 SMS and 5 milliseconds latency')

    def test_path_trailing_sentence_punct(self):
        out = h.normalize_text('see /tmp/foo.txt.')
        self.assertEqual(out, 'see slash tmp slash foo dot txt.')

    def test_amps_and_short_acronyms(self):
        out = h.normalize_text('cats & dogs ASAP FYI')
        self.assertIn('cats and dogs', out)
        self.assertIn('as soon as possible', out)
        self.assertIn('for your information', out)


class RequestChunkTests(unittest.TestCase):
    def test_request_chunk_times_out_and_releases_lock(self):
        import socket, struct, threading, fcntl
        srv = socket.socket()
        srv.bind(('127.0.0.1', 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        conns = []

        def stall():
            c, _ = srv.accept()
            conns.append(c)
            time.sleep(1.0)

        t = threading.Thread(target=stall, daemon=True)
        t.start()
        with tempfile.TemporaryDirectory() as d:
            orig = (h.PORT, h.D, h.REQUEST_LOCK, h.HIGGS_TIMEOUT)
            h.PORT, h.D, h.HIGGS_TIMEOUT = port, d, 0.2
            h.REQUEST_LOCK = os.path.join(d, 'higgs-request.lock')
            try:
                start = time.time()
                with self.assertRaises(RuntimeError) as cm:
                    h.request_chunk('hi', lambda _: None)
                self.assertIn('timed out', str(cm.exception))
                self.assertLess(time.time() - start, 0.9)
                with open(h.REQUEST_LOCK, 'w') as lf:
                    fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(lf, fcntl.LOCK_UN)
            finally:
                h.PORT, h.D, h.REQUEST_LOCK, h.HIGGS_TIMEOUT = orig
                for c in conns:
                    c.close()
                srv.close()

    def test_request_chunk_times_out_waiting_for_lock(self):
        import fcntl
        with tempfile.TemporaryDirectory() as d:
            orig = (h.D, h.REQUEST_LOCK, h.HIGGS_TIMEOUT)
            h.D, h.REQUEST_LOCK, h.HIGGS_TIMEOUT = d, os.path.join(d, 'req.lock'), 0.2
            try:
                with open(h.REQUEST_LOCK, 'w') as held:
                    fcntl.flock(held, fcntl.LOCK_EX)
                    start = time.time()
                    with self.assertRaises(RuntimeError) as cm:
                        h.request_chunk('hi', lambda _: None)
                    self.assertIn('timed out', str(cm.exception))
                    self.assertLess(time.time() - start, 0.9)
            finally:
                h.D, h.REQUEST_LOCK, h.HIGGS_TIMEOUT = orig

    def _cleanup_env(self, d, live_on):
        voice = os.path.join(d, 'voice-on')
        if live_on:
            open(voice, 'w').close()
        return (h.VOICE_ON, h.D, h.REQUEST_LOCK, h.port_open, h.unload_server), voice

    def test_cleanup_skips_when_live_on(self):
        with tempfile.TemporaryDirectory() as d:
            orig, voice = self._cleanup_env(d, live_on=True)
            h.VOICE_ON = voice
            h.D = d
            h.REQUEST_LOCK = os.path.join(d, 'req.lock')
            try:
                with mock.patch.object(h, 'port_open', return_value=True), \
                        mock.patch.object(h, 'unload_server') as unload:
                    h.cleanup_if_not_live()
                self.assertFalse(unload.called)
            finally:
                h.VOICE_ON, h.D, h.REQUEST_LOCK, h.port_open, h.unload_server = orig

    def test_cleanup_unloads_when_live_off(self):
        import fcntl
        with tempfile.TemporaryDirectory() as d:
            orig, voice = self._cleanup_env(d, live_on=False)
            h.VOICE_ON = voice
            h.D = d
            h.REQUEST_LOCK = os.path.join(d, 'req.lock')
            try:
                with mock.patch.object(h, 'port_open', return_value=True), \
                        mock.patch.object(h, 'unload_server') as unload:
                    h.cleanup_if_not_live()
                self.assertEqual(unload.call_count, 1)
                with open(h.REQUEST_LOCK, 'w') as lf:
                    fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(lf, fcntl.LOCK_UN)
            finally:
                h.VOICE_ON, h.D, h.REQUEST_LOCK, h.port_open, h.unload_server = orig

    def test_cleanup_skips_when_request_lock_busy(self):
        import fcntl
        with tempfile.TemporaryDirectory() as d:
            orig, voice = self._cleanup_env(d, live_on=False)
            h.VOICE_ON = voice
            h.D = d
            h.REQUEST_LOCK = os.path.join(d, 'req.lock')
            try:
                with open(h.REQUEST_LOCK, 'w') as held:
                    fcntl.flock(held, fcntl.LOCK_EX)
                    with mock.patch.object(h, 'port_open', return_value=True), \
                            mock.patch.object(h, 'unload_server') as unload:
                        h.cleanup_if_not_live()
                    self.assertFalse(unload.called)
            finally:
                h.VOICE_ON, h.D, h.REQUEST_LOCK, h.port_open, h.unload_server = orig


if __name__ == '__main__':
    unittest.main(verbosity=2)
