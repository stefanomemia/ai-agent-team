"""Offline tests for publish guard rails, upload chunk plan, secret store and caption timing."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from va import captions, config, ledger, secure_store, tiktok

MB = 1024 * 1024


class ChunkPlan(unittest.TestCase):
    def test_small_file_single_chunk(self):
        self.assertEqual(tiktok.chunk_plan(3 * MB), [(0, 3 * MB - 1)])

    def test_between_5mb_and_chunk_is_single_whole_chunk(self):
        src = tiktok._source_info_from_size(7 * MB)
        self.assertEqual((src["chunk_size"], src["total_chunk_count"]), (7 * MB, 1))

    def test_title_truncated_in_utf16_units(self):
        self.assertEqual(tiktok._utf16_truncate("a" * 2199 + "\U0001F600", 2200), "a" * 2199)

    def test_remainder_merged_into_last_chunk(self):
        size = 25 * MB + 123
        plan = tiktok.chunk_plan(size)
        self.assertEqual(len(plan), 2)  # floor(25MB/10MB)
        self.assertEqual(plan[0], (0, 10 * MB - 1))
        self.assertEqual(plan[-1], (10 * MB, size - 1))
        self.assertLessEqual(plan[-1][1] - plan[-1][0] + 1, 128 * MB)

    def test_ranges_contiguous(self):
        size = 97 * MB + 5
        plan = tiktok.chunk_plan(size)
        self.assertEqual(plan[0][0], 0)
        self.assertEqual(plan[-1][1], size - 1)
        for (a, b), (c, _) in zip(plan, plan[1:]):
            self.assertEqual(b + 1, c)


class Ledger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(ledger, "LEDGER", Path(self.tmp.name) / "log.json")
        self.patch.start()
        self.meta = {"approved": True, "sha256": "abc", "job": "j1"}

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_requires_approval(self):
        self.assertIn("not approved", ledger.check("a", {**self.meta, "approved": False}).lower())

    def test_blocks_same_file_on_second_account(self):
        ledger.record("a", self.meta, "p1", "draft")
        self.assertIn("variant", ledger.check("b", self.meta))

    def test_blocks_repost_same_account(self):
        ledger.record("a", self.meta, "p1", "draft")
        self.assertIn("Already sent", ledger.check("a", self.meta))

    def test_spacing_and_daily_cap(self):
        ledger.record("a", {**self.meta, "sha256": "x1"}, "p1", "draft")
        self.assertIn("wait", ledger.check("a", self.meta))
        later = time.time() + 3 * 3600
        self.assertIsNone(ledger.check("a", self.meta, now=later))
        for i in range(config.MAX_POSTS_PER_ACCOUNT_PER_DAY):
            ledger.record("b", {**self.meta, "sha256": f"y{i}"}, f"q{i}", "draft")
        self.assertIn("cap", ledger.check("b", {**self.meta, "sha256": "new"}, now=time.time() + 3 * 3600))


class SecretStore(unittest.TestCase):
    def test_dpapi_roundtrip_is_encrypted(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(secure_store, "STORE", Path(tmp) / "s.dpapi"):
            secure_store.put("k", {"secret": "hunter2-dummy"})
            self.assertEqual(secure_store.get("k"), {"secret": "hunter2-dummy"})
            self.assertNotIn(b"hunter2", (Path(tmp) / "s.dpapi").read_bytes())


class Captions(unittest.TestCase):
    def test_fallback_timings_cover_duration(self):
        words = captions.fallback_timings(["one two three", "four five"], [2.0, 1.0])
        self.assertEqual([w for _, _, w in words], ["one", "two", "three", "four", "five"])
        self.assertLessEqual(words[-1][1], 3.0)
        self.assertGreaterEqual(words[3][0], 2.0)

    def test_align_uses_script_words_with_whisper_times(self):
        heard = [(0.0, 0.4, "Outlook"), (0.4, 0.6, "e"), (0.6, 1.4, "Nteamsit"), (1.4, 1.7, "sono"), (1.7, 2.0, "giù.")]
        out = captions.align_to_script("Outlook e Teams è sono giù.", heard)
        self.assertEqual([w for _, _, w in out], ["Outlook", "e", "Teams", "è", "sono", "giù."])
        self.assertEqual(out[0][:2], (0.0, 0.4))
        self.assertTrue(0.6 <= out[2][0] < out[3][0] < 1.4 + 1e-9)
        self.assertEqual(out[-1][:2], (1.7, 2.0))

    def test_ass_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = captions.write_ass([(0, 0.5, "hi"), (0.5, 1, "{x}")], Path(tmp) / "s.ass")
            text = path.read_text(encoding="utf-8")
            self.assertIn("Dialogue:", text)
            self.assertNotIn("{x}", text)


class NewsClaims(unittest.TestCase):
    def _script(self, claims):
        from va.script_writer import Claim, Scene, Script
        srcs = [{"outlet": "A", "title": "Microsoft outage hits Outlook and Teams worldwide", "url": "u1", "summary": ""},
                {"outlet": "B", "title": "Microsoft Outlook and Teams outage: services being restored", "url": "u2", "summary": ""},
                {"outlet": "C", "title": "Unrelated sports result", "url": "u3", "summary": ""}]
        return Script("t", "h", [Scene("n", "p")], "c", sources=srcs, claims=[Claim(t, s) for t, s in claims])

    def test_lexical_support_counts_uncited_sources(self):
        sc = self._script([("Microsoft outage hits Outlook and Teams", ["u1"])])
        self.assertEqual(sc.unsupported_claims(), [])

    def test_single_source_detail_blocked(self):
        sc = self._script([("Nearly 130,000 users reported problems since 1PM", ["u1"])])
        self.assertEqual(len(sc.unsupported_claims()), 1)

    def test_unknown_urls_do_not_count(self):
        sc = self._script([("Aliens landed in Rome yesterday evening", ["x", "y"])])
        self.assertEqual(len(sc.unsupported_claims()), 1)


class LenientJson(unittest.TestCase):
    def test_skips_broken_card_keeps_rest(self):
        from va.trends import _lenient_objects
        text = '[{"id":"a","x":1},{"id":"b" "bad"},{"id":"c","s":"q}{"}]'
        self.assertEqual([o["id"] for o in _lenient_objects(text)], ["a", "c"])


class Scheduler(unittest.TestCase):
    def setUp(self):
        from va import scheduler
        self.s = scheduler
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.patches = [mock.patch.object(scheduler, "QUEUE", d / "q.json"),
                        mock.patch.object(scheduler, "PREFS", d / "p.json"),
                        mock.patch.object(ledger, "LEDGER", d / "l.json"),
                        mock.patch.object(config, "OUTPUT_DIR", d)]
        for p in self.patches:
            p.start()
        for name, sha in (("job1", "s1"), ("job2", "s2")):
            (d / name).mkdir()
            (d / name / "video.mp4").write_bytes(b"x")
            (d / name / "meta.json").write_text(
                '{"job": "%s", "sha256": "%s", "approved": true, "caption": "c", "video": "video.mp4"}' % (name, sha))

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_fires_at_slot_with_fake_publisher(self):
        settings = tiktok.PostSettings(privacy_level="SELF_ONLY", allow_comment=True).to_dict()
        item = self.s.enqueue("job1", "acctA", mode="direct", settings=settings, slot=time.time() + 3600)
        sent = []
        fake = lambda acct, path, cap, mode, settings, duration_s: sent.append((acct, mode, settings)) or "pub-1"
        self.assertEqual(self.s.run_due(now=time.time(), publisher=fake), [])  # not due yet
        fired = self.s.run_due(now=item["slot"] + 60, publisher=fake)
        self.assertEqual(fired[0]["status"], "sent")
        self.assertEqual(sent, [("acctA", "direct", settings)])
        self.assertEqual(ledger.entries()[0]["publish_id"], "pub-1")

    def test_direct_without_settings_rejected(self):
        with self.assertRaises(ValueError):
            self.s.enqueue("job1", "acctA", mode="direct", slot=time.time() + 3600)

    def test_legacy_item_keeps_its_privacy(self):
        item = self.s.enqueue("job1", "acctA", slot=time.time() + 3600)
        items = self.s.queue()
        items[0].update(mode="direct", privacy="SELF_ONLY", settings={})
        self.s._save_queue(items)
        fake = mock.Mock(return_value="p")
        self.s.run_due(now=item["slot"] + 60, publisher=fake)
        self.assertEqual(fake.call_args.kwargs["settings"], {"privacy_level": "SELF_ONLY"})

    def test_missed_slot_not_posted_late(self):
        item = self.s.enqueue("job1", "acctA", slot=time.time() + 3600)
        fake = mock.Mock(return_value="x")
        fired = self.s.run_due(now=item["slot"] + 3 * 3600, publisher=fake)
        self.assertEqual(fired, [])
        self.assertEqual(self.s.queue()[0]["status"], "missed")
        fake.assert_not_called()

    def test_accounts_staggered(self):
        slot = time.time() + 5 * 3600
        self.s.enqueue("job1", "acctA", slot=slot)
        with self.assertRaises(ValueError):
            self.s.enqueue("job2", "acctB", slot=slot + 10 * 60)
        self.assertIsNotNone(self.s.enqueue("job2", "acctB", slot=slot + 60 * 60))

    def test_unapproved_rejected(self):
        meta = config.OUTPUT_DIR / "job1" / "meta.json"
        meta.write_text(meta.read_text().replace("true", "false"))
        with self.assertRaises(ValueError):
            self.s.enqueue("job1", "acctA", slot=time.time() + 3600)

    def test_propose_slot_respects_gap(self):
        first = self.s.propose_slot("acctA")
        self.s.enqueue("job1", "acctA", slot=first)
        second = self.s.propose_slot("acctA")
        self.assertGreaterEqual(second - first, config.MIN_HOURS_BETWEEN_POSTS * 3600)


INFO = {"creator_nickname": "Nick", "privacy_level_options": ["PUBLIC_TO_EVERYONE", "SELF_ONLY"],
        "comment_disabled": False, "duet_disabled": True, "stitch_disabled": False, "max_video_post_duration_sec": 600}


class PostSettingsRules(unittest.TestCase):
    def test_privacy_has_no_default(self):
        self.assertIn("privacy", tiktok.settings_problems(tiktok.PostSettings(), INFO)[0])

    def test_privacy_must_be_offered(self):
        s = tiktok.PostSettings(privacy_level="FOLLOWER_OF_CREATOR")
        self.assertTrue(tiktok.settings_problems(s, INFO))

    def test_disclosure_needs_a_choice(self):
        s = tiktok.PostSettings(privacy_level="PUBLIC_TO_EVERYONE", commercial=True)
        self.assertTrue(tiktok.settings_problems(s, INFO))
        s.your_brand = True
        self.assertEqual(tiktok.settings_problems(s, INFO), [])
        self.assertIn("Promotional content", tiktok.disclosure_label(s))

    def test_branded_content_cannot_be_private(self):
        s = tiktok.PostSettings(privacy_level="SELF_ONLY", commercial=True, branded_content=True)
        self.assertTrue(tiktok.settings_problems(s, INFO))
        self.assertIn("Branded Content Policy", tiktok.consent_markdown(s))

    def test_too_long_blocked(self):
        s = tiktok.PostSettings(privacy_level="SELF_ONLY")
        self.assertTrue(tiktok.settings_problems(s, INFO, duration_s=601))
        self.assertEqual(tiktok.settings_problems(s, INFO, duration_s=86), [])

    def test_post_info_respects_creator_locks_and_defaults_off(self):
        s = tiktok.PostSettings(privacy_level="SELF_ONLY", allow_comment=True, allow_duet=True)
        p = tiktok.build_post_info("cap", s, INFO)
        self.assertEqual((p["disable_comment"], p["disable_duet"], p["disable_stitch"]), (False, True, True))
        self.assertTrue(p["is_aigc"])
        self.assertFalse(p["brand_organic_toggle"] or p["brand_content_toggle"])

    def test_brand_toggles_only_when_disclosed(self):
        s = tiktok.PostSettings(privacy_level="PUBLIC_TO_EVERYONE", your_brand=True, branded_content=True)
        p = tiktok.build_post_info("c", s, INFO)
        self.assertFalse(p["brand_organic_toggle"] or p["brand_content_toggle"])
        s.commercial = True
        p = tiktok.build_post_info("c", s, INFO)
        self.assertTrue(p["brand_organic_toggle"] and p["brand_content_toggle"])


class VoiceTightening(unittest.TestCase):
    def test_long_pauses_cut_and_edges_trimmed(self):
        import numpy as np
        from va import tts
        rate = 24000
        tone = (0.3 * np.sin(np.arange(rate) * 2 * np.pi * 220 / rate)).astype(np.float32)
        silence = lambda s: np.zeros(int(rate * s), dtype=np.float32)
        raw = np.concatenate([silence(0.5), tone, silence(1.5), tone, silence(0.8)])
        out = tts.tighten(raw, rate)
        # 2 s of speech + at most one capped pause + tiny release tail
        self.assertLess(len(out) / rate, 2.0 + tts.MAX_PAUSE_S + 0.1)
        self.assertGreater(len(out) / rate, 2.0)

    def test_all_silence_untouched(self):
        import numpy as np
        from va import tts
        raw = np.zeros(24000, dtype=np.float32)
        self.assertEqual(len(tts.tighten(raw, 24000)), 24000)


if __name__ == "__main__":
    unittest.main()
