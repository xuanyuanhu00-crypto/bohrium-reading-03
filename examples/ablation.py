"""Reproducible development ablation for translation verification.

Baseline: segment IDs plus the set of numeric tokens, ignoring units and ordered
condition-value correspondence. This is an ablation, not the base Agent.
"""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
VERIFIER = ROOT / "scripts" / "verify_translation.py"
NUM = re.compile(r"(?<![a-z0-9_.+-])[+-]?\d+(?:\.\d+)?(?!\d|\.\d)", re.I)
SOURCE = (
    "The compressive strengths for test mortars at 28 d and 90 d are acquired "
    "as 87% and 91% of that for the control mortars, respectively."
)
TABLE = "| Mix | 7 d (MPa) | 28 d (MPa) |\n| CS3 | 26.7 | 42.6 |"


def baseline(source, target):
    return set(NUM.findall(source)) <= set(NUM.findall(target))


def current(source, target):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        paths = {name: root / f"{name}.json" for name in ("source", "translated", "terms", "report")}
        paths["source"].write_text(json.dumps({"segments": [{"id": "s1", "source_text": source}]}), encoding="utf-8")
        paths["translated"].write_text(json.dumps({"segments": [{"id": "s1", "target_text": target}]}), encoding="utf-8")
        paths["terms"].write_text(json.dumps({"terms": []}), encoding="utf-8")
        proc = subprocess.run([
            sys.executable, str(VERIFIER), "--source", str(paths["source"]),
            "--translated", str(paths["translated"]), "--terms", str(paths["terms"]),
            "--out", str(paths["report"]),
        ], capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr)
        report = json.loads(paths["report"].read_text(encoding="utf-8"))
        return report["summary"]["failed_checks_total"] == 0, report["summary"]


def main():
    cases = [
        {"id": "correct_mapping", "source": SOURCE,
         "target": "试验砂浆在 28 d 和 90 d 的抗压强度分别为对照砂浆的 87% 和 91%。", "error": False},
        {"id": "swapped_ages", "source": SOURCE,
         "target": "试验砂浆在 28 d 和 90 d 的抗压强度分别为对照砂浆的 91% 和 87%。", "error": True},
        {"id": "swapped_table_cell", "source": TABLE,
         "target": "| Mix | 7 d (MPa) | 28 d (MPa) |\n| CS3 | 42.6 | 26.7 |", "error": True},
        {"id": "swapped_units", "source": "Measured at 5 mA and 10 mV.",
         "target": "在 5 mV 和 10 mA 下测量。", "error": True},
        {"id": "correct_table", "source": TABLE, "target": TABLE, "error": False},
        {"id": "correct_units", "source": "Measured at 5 mA and 10 mV.",
         "target": "在 5 mA 和 10 mV 下测量。", "error": False},
        {"id": "reordered_nonnumeric_conditions",
         "source": "For A and B, the values were 10% and 20%, respectively.",
         "target": "B 和 A 的数值分别为 20% 和 10%。", "error": False},
    ]
    rows = []
    for case in cases:
        passed, summary = current(case["source"], case["target"])
        rows.append({**case, "baseline_pass": baseline(case["source"], case["target"]),
                     "current_pass": passed, "failed_checks": summary["failed_checks_total"]})
    errors = [row for row in rows if row["error"]]
    correct = [row for row in rows if not row["error"]]
    report = {
        "scope": "Synthetic development ablation; not a base-Agent or official benchmark.",
        "baseline": "Segment presence and numeric-token set only; units and correspondence disabled.",
        "cases": rows,
        "metrics": {
            "cases_total": len(rows),
            "baseline_errors_detected": sum(not row["baseline_pass"] for row in errors),
            "current_errors_detected": sum(not row["current_pass"] for row in errors),
            "baseline_correct_accepted": sum(row["baseline_pass"] for row in correct),
            "current_correct_accepted": sum(row["current_pass"] for row in correct),
        },
        "innovation_evidence": "Ordered respectively mappings, table cells and unit-value pairs detect errors that numeric presence alone accepts.",
        "limits": "Semantic faithfulness, pronouns and unrecoverable table layouts still require review.",
    }
    output = Path(__file__).resolve().parent / "ablation-report.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["metrics"], ensure_ascii=False))


if __name__ == "__main__":
    main()
