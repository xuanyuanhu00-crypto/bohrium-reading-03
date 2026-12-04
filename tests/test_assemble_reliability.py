import io
import json
import os
from contextlib import redirect_stderr
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "assemble_result.py"
sys.path.insert(0, str(ROOT / "scripts"))
import assemble_result  # noqa: E402
from verify_translation import verify_translation  # noqa: E402


class AssembleReliabilityTests(unittest.TestCase):
    def test_bom_input_is_read_and_stale_report_is_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.json"
            translated = root / "translated.json"
            terms = root / "terms.json"
            report = root / "verification.json"
            case = root / "case.json"
            output = root / "result.json"
            bilingual = root / "bilingual.md"
            source.write_text(json.dumps({"segments": [
                {"id": "txt-1", "source_text": "A measurement."}
            ]}), encoding="utf-8")
            translated.write_text(json.dumps({"segments": [
                {"id": "txt-1", "target_text": "一次测量。", "status": "translated"}
            ]}), encoding="utf-8-sig")
            terms.write_text(json.dumps({"terms": []}), encoding="utf-8")
            report.write_text(json.dumps({
                "meta": {"input_sha256": {"source": "stale", "translated": "stale", "terms": "stale"}},
                "summary": {"segments_missing": 0, "failed_checks_total": 0},
                "human_review": [],
            }), encoding="utf-8")
            case.write_text(json.dumps({
                "case_id": "bom-stale", "output_contract": {"segments": "array"}
            }), encoding="utf-8")
            proc = subprocess.run([
                sys.executable, str(SCRIPT), "--case", str(case),
                "--source", str(source), "--translated", str(translated),
                "--terms", str(terms), "--verification", str(report),
                "--out", str(output), "--bilingual-out", str(bilingual),
            ], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "partial")
            self.assertIn("重新校验", result["status_reason"])
            self.assertTrue(bilingual.is_file())

    def test_hash_bound_forged_report_cannot_override_live_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.json"
            translated = root / "translated.json"
            terms = root / "terms.json"
            report = root / "verification.json"
            output = root / "result.json"
            bilingual = root / "bilingual.md"
            source.write_text(json.dumps({"segments": [
                {"id": "s1", "source_text": "Measured at 5 mV."}
            ]}), encoding="utf-8")
            translated.write_text(json.dumps({"segments": [
                {"id": "s1", "target_text": "在 6 mV 下测量。", "status": "translated"}
            ]}), encoding="utf-8")
            terms.write_text(json.dumps({"terms": []}), encoding="utf-8")
            hashes = {label: sha256(path.read_bytes()).hexdigest()
                      for label, path in (("source", source), ("translated", translated),
                                          ("terms", terms))}
            report.write_text(json.dumps({
                "pass": True,
                "meta": {"verifier": "translation-verifier", "input_sha256": hashes},
                "summary": {"segments_total": 1, "segments_translated": 1,
                            "segments_missing": 0, "failed_checks_total": 0,
                            "correspondence_unresolved": 0},
                "human_review": [],
            }), encoding="utf-8")
            proc = subprocess.run([
                sys.executable, str(SCRIPT), "--case-id", "forged-report",
                "--source", str(source), "--translated", str(translated),
                "--terms", str(terms), "--verification", str(report),
                "--out", str(output), "--bilingual-out", str(bilingual),
            ], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["verification"]["numbers_missing"], 1)
            self.assertGreater(result["verification"]["failed_checks_total"], 0)
            self.assertTrue(any(item["type"] == "external_verification_mismatch"
                                for item in result["uncertainty"]))
            self.assertFalse(any(item["type"] == "stale_verification"
                                 for item in result["uncertainty"]))

    def test_second_output_replace_failure_rolls_back_first_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.json"
            translated = root / "translated.json"
            terms = root / "terms.json"
            report = root / "verification.json"
            output = root / "result.json"
            bilingual = root / "bilingual.md"
            source_data = {"segments": [{"id": "s1", "source_text": "Text"}]}
            translated_data = {"segments": [
                {"id": "s1", "target_text": "译文", "status": "translated"}
            ]}
            terms_data = {"terms": []}
            source.write_text(json.dumps(source_data), encoding="utf-8")
            translated.write_text(json.dumps(translated_data), encoding="utf-8")
            terms.write_text(json.dumps(terms_data), encoding="utf-8")
            actual = verify_translation(
                source_data, translated_data, terms_data,
                input_paths={"source": str(source), "translated": str(translated),
                             "terms": str(terms)})
            report.write_text(json.dumps(actual), encoding="utf-8")
            old_result = '{"status":"success","marker":"old-result"}\n'
            old_bilingual = "old bilingual\n"
            output.write_text(old_result, encoding="utf-8")
            bilingual.write_text(old_bilingual, encoding="utf-8")

            real_replace = os.replace
            injected = False

            def fail_second_output_once(src, dst):
                nonlocal injected
                if Path(dst) == bilingual and not injected:
                    injected = True
                    raise OSError("injected bilingual publication failure")
                return real_replace(src, dst)

            stderr = io.StringIO()
            with mock.patch.object(assemble_result.os, "replace",
                                   side_effect=fail_second_output_once), redirect_stderr(stderr):
                returncode = assemble_result.main([
                    "--case-id", "publish-rollback", "--source", str(source),
                    "--translated", str(translated), "--terms", str(terms),
                    "--verification", str(report), "--out", str(output),
                    "--bilingual-out", str(bilingual),
                ])
            self.assertEqual(returncode, 1)
            self.assertTrue(injected)
            self.assertEqual(output.read_text(encoding="utf-8"), old_result)
            self.assertEqual(bilingual.read_text(encoding="utf-8"), old_bilingual)
            self.assertEqual(list(root.glob(".*.tmp")), [])
            self.assertEqual(list(root.glob(".*.bak")), [])


if __name__ == "__main__":
    unittest.main()
