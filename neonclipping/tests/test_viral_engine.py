import contextlib
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import analytics_engine
import quality_gate
import viral_engine


class ViralEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_viral_score_weights_and_heuristic_mode(self):
        self.assertAlmostEqual(sum(viral_engine.SCORE_WEIGHTS.values()), 1.0, places=6)
        clip = {
            "title": "Insane clutch at the final second!",
            "hook": "Wait until you see what happens next",
            "transcript": "Wait! No way that actually worked in the final second!",
            "start": 10.0,
            "end": 35.0,
            "words": [{"start": 0.2, "end": 0.6, "text": "Wait"}, {"start": 0.7, "end": 1.1, "text": "no"}, {"start": 1.2, "end": 1.6, "text": "way"}],
            "features": {"loud": 0.8, "shout": 0.7, "motion": 0.75, "cuts": 0.5, "llm": 0.85, "replay": 0.8},
            "parts": {"hook": 9, "engagement": 8, "value": 8, "shareability": 8},
        }
        res = viral_engine.score_clip(clip, self.data)
        self.assertFalse(res["calibrated"])
        self.assertEqual(res["mode"], "heuristic")
        self.assertTrue(60 <= res["score"] <= 100)
        self.assertEqual(set(res["breakdown"].keys()), set(viral_engine.SCORE_WEIGHTS.keys()))
        self.assertTrue(isinstance(res["explanations"], list) and isinstance(res["suggestions"], list))

    def test_metadata_variants_grounded_and_platform_limited(self):
        clip = {
            "file": "a" * 32,
            "title": "Unbelievable comeback in round 5",
            "hook": "Everyone thought we lost round 5",
            "transcript": "Everyone thought we lost round 5. Then we hit the final shot!",
            "hashtags": ["gaming", "clutch"],
        }
        meta = viral_engine.generate_metadata_variants(clip, self.data)
        self.assertGreaterEqual(len(meta["titles"]), 2)
        self.assertGreaterEqual(len(meta["hooks"]), 2)
        self.assertLessEqual(len(meta["platform_captions"]["twitter"]), 280)
        self.assertIn("#Shorts", meta["platform_captions"]["youtube"])
        self.assertGreaterEqual(len(meta["thumbnail_concepts"]), 2)

    def test_quality_gate_pass_reject_and_manual_override(self):
        cid = "b" * 32
        (self.data / f"{cid}.mp4").write_bytes(b"0" * 2048)
        (self.data / f"{cid}.srt").write_text("1\n00:00:00,200 --> 00:00:02,500\nCrazy play right here!\n", encoding="utf-8")
        good = quality_gate.evaluate(self.data, cid, {"title": "Crazy play", "meta": {"w": 1080, "h": 1920, "duration": 22.0}})
        self.assertTrue(good["passed"])
        self.assertEqual(good["status"], "approved")

        bad = quality_gate.evaluate(self.data, cid, {"title": "Horizontal", "meta": {"w": 1920, "h": 1080, "duration": 22.0}})
        self.assertFalse(bad["passed"])
        self.assertEqual(bad["status"], "rejected")

        quality_gate.set_override(self.data, cid, approved=True, note="Manual approval")
        overridden = quality_gate.evaluate(self.data, cid, {"title": "Horizontal", "meta": {"w": 1920, "h": 1080, "duration": 22.0}})
        self.assertTrue(overridden["passed"])
        self.assertEqual(overridden["override"]["note"], "Manual approval")

    def test_analytics_and_self_learning_calibration(self):
        for i in range(6):
            cid = f"{i:032x}"
            (self.data / f"{cid}.mp4").write_bytes(b"0" * 2048)
            (self.data / f"{cid}.json").write_text(
                json.dumps({"settings": {"title": f"Clip {i}", "viral_score": 60 + i * 5}, "result": {"meta": {"w": 1080, "h": 1920, "duration": 20 + i * 3}}}),
                encoding="utf-8",
            )
            analytics_engine.record_metric(
                self.data,
                {
                    "post_id": f"post_{i}",
                    "clip_id": cid,
                    "platform": "youtube" if i % 2 == 0 else "tiktok",
                    "channel": "Main",
                    "niche": "gaming",
                    "category": "action" if i % 2 == 0 else "humour",
                    "duration": 20 + i * 3,
                    "hook_pattern": "question" if i > 2 else "statement",
                    "editing_style": "stack",
                    "views": 500 * (i + 1),
                    "avg_pct_viewed": 55.0 + i * 6.0,
                    "likes": 40 * (i + 1),
                    "comments": 5 * (i + 1),
                    "shares": 3 * (i + 1),
                    "viral_score": 60 + i * 5,
                    "breakdown": {
                        "hook_strength": 50 + i * 8,
                        "entertainment_emotion": 55 + i * 6,
                        "retention_potential": 60 + i * 5,
                        "storytelling_payoff": 65,
                        "shareability": 50 + i * 7,
                        "replay_potential": 55 + i * 4,
                        "av_quality": 85,
                    },
                },
            )
        cal = analytics_engine.calibrate(self.data)
        self.assertTrue(cal["calibrated"])
        self.assertEqual(cal["samples"], 6)
        self.assertAlmostEqual(sum(cal["weights"].values()), 1.0, places=2)
        dash = analytics_engine.dashboard_summary(self.data)
        self.assertEqual(dash["total_clips"], 6)
        self.assertEqual(dash["published_videos"], 6)
        self.assertEqual(len(dash["platform_comparison"]), 2)


if __name__ == "__main__":
    unittest.main()
