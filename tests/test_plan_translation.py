from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from plan_translation import build_batches
from verify_translation import segment_digest, verify_translation


class TranslationPlanTests(unittest.TestCase):
    def test_same_id_with_edited_source_reopens_and_blocks_stale_translation(self):
        old = {"id": "s1", "source_text": "The material hardens after curing."}
        new = {**old, "source_text": "The material softens after curing."}
        translated = {"segments": [{"id": "s1", "target_text": "材料养护后硬化。",
                                    "source_sha256": segment_digest(old)}]}
        self.assertEqual(build_batches({"segments": [old]}, translated, 200), ([], 1))
        batches, count = build_batches({"segments": [new]}, translated, 200)
        self.assertEqual(count, 0)
        self.assertTrue(batches[0][0]["source_changed"])
        self.assertEqual(batches[0][0]["source_sha256"], segment_digest(new))
        self.assertEqual(verify_translation({"segments": [new]}, translated, {})["summary"]["stale_source_segments"], 1)

    def test_changed_glossary_reopens_only_the_inconsistent_segment(self):
        source = {"segments": [
            {"id": "s1", "source_text": "Cement hydration causes hardening."},
            {"id": "s2", "source_text": "Cement hydration proceeds slowly."},
            {"id": "s3", "source_text": "Other observations."},
        ]}
        translated = {"segments": [
            {"id": "s1", "target_text": "水泥水化使材料硬化。"},
            {"id": "s2", "target_text": "水泥湿润过程较慢。"},
            {"id": "s3", "target_text": "其他观测。"},
        ]}
        terms = {"terms": [{"source": "cement hydration", "target": "水泥水化", "locked": True}]}
        self.assertEqual(build_batches(source, translated, 200), ([], 3))
        batches, done = build_batches(source, translated, 200, terms)
        self.assertEqual(done, 2)
        self.assertEqual([[item["id"] for item in batch] for batch in batches], [["s2"]])
        self.assertEqual(batches[0][0]["terminology_to_recheck"], ["cement hydration"])
        self.assertEqual(batches[0][0]["previous_target_tail"], "水泥水化使材料硬化。")

    def test_resume_skips_finished_ids_and_keeps_context(self):
        source = {"segments": [{"id": name, "source_text": text} for name, text in
                               (("s1", "Previous complete paragraph."), ("s2", "One short paragraph."),
                                ("s3", "An unresolved value."), ("s4", "x" * 55))]}
        translated = {"segments": [{"id": "s1", "target_text": "已完成"},
                                   {"id": "s3", "target_text": "待核实", "status": "uncertain"}]}
        batches, done = build_batches(source, translated, 30)
        self.assertEqual(done, 1)
        self.assertEqual([[item["id"] for item in batch] for batch in batches], [["s2"], ["s3"], ["s4"]])
        self.assertEqual(batches[0][0]["previous_source_tail"], "Previous complete paragraph.")
        self.assertEqual(len(batches[-1][0]["source_text"]), 55)
