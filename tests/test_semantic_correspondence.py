import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_translation.py"
SOURCE_TEXT = (
    "The compressive strength and strength development rate (SDR) for the mortars "
    "prepared by using PLC and blended cements with 30% UGCS (control mortars and "
    "test mortars) are shown in Table 4. As shown in Table 4, the test mortar gains "
    "compressive strength of 26.7 MPa at 7 d, which is less than 60% of the strength "
    "gained by the control mortar. The compressive strengths for test mortars at 28 d "
    "and 90 d are acquired as 87% and 91% of that for the control mortars, respectively."
)


class CorrespondenceTests(unittest.TestCase):
    def verify(self, source_text, target_text):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.json"
            translated = root / "translated.json"
            terms = root / "terms.json"
            report = root / "report.json"
            source.write_text(json.dumps({"segments": [
                {"id": "seg-1", "kind": "body", "source_text": source_text}
            ]}), encoding="utf-8")
            translated.write_text(json.dumps({"segments": [
                {"id": "seg-1", "target_text": target_text}
            ]}), encoding="utf-8")
            terms.write_text(json.dumps({"terms": []}), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--source", str(source),
                 "--translated", str(translated), "--terms", str(terms),
                 "--out", str(report)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(report.read_text(encoding="utf-8"))

    def test_swapped_respectively_values_fail(self):
        target = (
            "试验砂浆的抗压强度发展滞后。7 d 时试验砂浆强度为 26.7 MPa，"
            "低于对照砂浆的 60%。试验砂浆养护 28 d 和 90 d 的抗压强度分别为"
            "同期对照砂浆的 91% 和 87%。译文含 30% UGCS，见表 4 和表 4。"
        )
        report = self.verify(SOURCE_TEXT, target)
        self.assertGreater(report["summary"]["failed_checks_total"], 0)
        failed = [c for c in report["correspondence"]["checks"] if not c["pass"]]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["mismatches"][0]["condition"], "28")
        self.assertEqual(failed[0]["mismatches"][0]["source_value"], "87")
        self.assertEqual(failed[0]["mismatches"][0]["target_value"], "91")

    def test_correct_respectively_values_pass(self):
        target = (
            "使用 PLC 和掺 30% UGCS 的混合水泥制备的砂浆（对照砂浆和试验砂浆）"
            "的抗压强度与强度发展速率见表 4。如表 4 所示，试验砂浆在 7 d 时的"
            "抗压强度为 26.7 MPa，低于对照砂浆强度的 60%。试验砂浆在 28 d 和 "
            "90 d 的抗压强度分别为对照砂浆的 87% 和 91%。"
        )
        report = self.verify(SOURCE_TEXT, target)
        self.assertEqual(report["summary"]["correspondence_failed"], 0)
        self.assertEqual(report["summary"]["failed_checks_total"], 0)

    def test_table_cell_swap_fails_and_correct_table_passes(self):
        source = (
            "| Mix | 7 d (MPa) | 28 d (MPa) |\n"
            "| PLC | 46.8 | 48.9 |\n"
            "| CS3 | 26.7 | 42.6 |"
        )
        swapped = (
            "| Mix | 7 d (MPa) | 28 d (MPa) |\n"
            "| PLC | 46.8 | 48.9 |\n"
            "| CS3 | 42.6 | 26.7 |"
        )
        report = self.verify(source, swapped)
        table_checks = [c for c in report["correspondence"]["checks"]
                        if c.get("subtype") == "table"]
        self.assertFalse(table_checks[0]["pass"])
        self.assertEqual(table_checks[0]["mismatches"][0]["row"], "CS3")
        correct = self.verify(source, source)
        self.assertEqual(correct["summary"]["failed_checks_total"], 0)

    def test_comparator_direction_flip_fails(self):
        """原文 >80% 译作“低于 80%”必须判失败（比较方向翻转）。"""
        source = "The retention was >80% after 500 cycles."
        flipped = "500 次循环后保持率低于 80%。"
        report = self.verify(source, flipped)
        comp = [c for c in report["comparators"]["checks"] if not c["pass"]]
        self.assertTrue(comp, report["comparators"])
        self.assertIn("翻转", comp[0]["note"])

    def test_comparator_preserved_zh_and_symbol_pass(self):
        source = "The retention was >80% after 500 cycles."
        for ok in ("500 次循环后保持率超过 80%。", "500 次循环后保持率 >80%。"):
            report = self.verify(source, ok)
            failed = [c for c in report["comparators"]["checks"] if not c["pass"]]
            self.assertFalse(failed, (ok, report["comparators"]))

    def test_comparator_relation_dropped_fails(self):
        source = "The capacity was ≤500 mAh in all tests."
        report = self.verify(source, "所有测试中容量为 500 mAh。")
        comp = [c for c in report["comparators"]["checks"] if not c["pass"]]
        self.assertTrue(comp, report["comparators"])
        self.assertIn("丢失", comp[0]["note"])

    def test_reordered_nonnumeric_conditions_require_review_not_error(self):
        source = "For A and B, the values were 10% and 20%, respectively."
        target = "B 和 A 的数值分别为 20% 和 10%。"
        report = self.verify(source, target)
        self.assertEqual(report["summary"]["failed_checks_total"], 0)
        check = report["correspondence"]["checks"][0]
        self.assertTrue(check["pass"])
        self.assertFalse(check["checked"])


if __name__ == "__main__":
    unittest.main()
