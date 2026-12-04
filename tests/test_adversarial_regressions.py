import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from verify_translation import check_respectively, check_tables  # noqa: E402


class AdversarialTranslationTests(unittest.TestCase):
    def test_swapped_values_without_chinese_marker_are_checked(self):
        source = {"segments": [{"id": "s1", "source_text":
            "At 28 d and 90 d, the strengths were 87% and 91%, respectively."}]}
        translated = {"s1": {"target_text": "在 28 d 和 90 d 时，强度为 91% 和 87%。"}}
        checks = check_respectively(source, translated)
        self.assertTrue(checks[0]["checked"])
        self.assertFalse(checks[0]["pass"])

    def test_table_equal_numbers_with_swapped_units_fail(self):
        source_text = "| Sample | Strength | Volume |\n| A | 10 MPa | 10 mL |"
        target_text = "| 样品 | 强度 | 体积 |\n| A | 10 mL | 10 MPa |"
        checks = check_tables({"segments": [{"id": "s1", "source_text": source_text}]},
                              {"s1": {"target_text": target_text}})
        self.assertFalse(checks[0]["pass"])
        self.assertEqual(len(checks[0]["mismatches"]), 2)

    def assemble(self, root, source_segments, verification):
        paths = {name: root / f"{name}.json" for name in
                 ("source", "translated", "terms", "verification", "case")}
        paths["source"].write_text(json.dumps({"segments": source_segments}), encoding="utf-8")
        paths["translated"].write_text(json.dumps({"segments": [
            {"id": segment["id"], "target_text": "译文", "status": "translated"}
            for segment in source_segments]}), encoding="utf-8")
        paths["terms"].write_text(json.dumps({"terms": []}), encoding="utf-8")
        paths["verification"].write_text(json.dumps(verification), encoding="utf-8")
        paths["case"].write_text(json.dumps({"case_id": "adversarial", "output_contract": {}}), encoding="utf-8")
        output = root / "result.json"
        proc = subprocess.run([
            sys.executable, str(ROOT / "scripts/assemble_result.py"),
            "--case", str(paths["case"]), "--source", str(paths["source"]),
            "--translated", str(paths["translated"]), "--terms", str(paths["terms"]),
            "--verification", str(paths["verification"]), "--out", str(output),
            "--bilingual-out", str(root / "bilingual.md")], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(output.read_text(encoding="utf-8"))

    def test_empty_source_cannot_succeed(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.assemble(Path(tmp), [], {"summary": {
                "segments_total": 0, "segments_missing": 0,
                "failed_checks_total": 1, "correspondence_unresolved": 0}})
            self.assertEqual(result["status"], "partial")
            self.assertIn("空输入", result["status_reason"])

    def test_unbound_report_cannot_succeed(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.assemble(Path(tmp), [{"id": "s1", "source_text": "Text"}], {
                "summary": {"segments_total": 1, "segments_missing": 0,
                            "failed_checks_total": 0, "correspondence_unresolved": 0}})
            self.assertEqual(result["status"], "partial")
            self.assertTrue(any(item["type"] == "stale_verification" for item in result["uncertainty"]))

    def test_output_collision_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "same.json"
            target.write_text("{}", encoding="utf-8")
            proc = subprocess.run([
                sys.executable, str(ROOT / "scripts/assemble_result.py"), "--case-id", "x",
                "--source", str(target), "--translated", str(target), "--terms", str(target),
                "--verification", str(target), "--out", str(target), "--bilingual-out", str(target),
            ], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(target.read_text(encoding="utf-8"), "{}")


if __name__ == "__main__":
    unittest.main()
