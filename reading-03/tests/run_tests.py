"""End-to-end self-test for the translation skill scripts (single process).

Runs extract_source -> (simulate model terminology + translation) ->
verify_translation -> assemble_result on a synthetic English sample, plus a
negative case with a deliberate terminology error to confirm the verifier
detects it. All data is synthetic and marked as a test fixture.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import extract_source  # noqa: E402
import verify_translation  # noqa: E402
import assemble_result  # noqa: E402

WORK = Path(__file__).resolve().parent / "work"
WORK.mkdir(parents=True, exist_ok=True)

# 1. deterministic extraction (text path, no PDF engine needed)
rc = extract_source.main([
    "--input", str(ROOT / "tests" / "sample.txt"),
    "--out", str(WORK / "source.json"),
])
assert rc == 0, "extract_source failed"
source = json.loads((WORK / "source.json").read_text(encoding="utf-8"))
seg_ids = [s["id"] for s in source["segments"]]
print("segments:", seg_ids)
print("term candidates:", [t["term"] for t in source["terminology_candidates"]][:12])
print("numbers:", [(n["value"], n["unit"]) for n in source["numbers_units"]][:8])
print("citations:", [c["marker"] for c in source["citations"]])

# 2. simulate model: locked terminology + paragraph-aligned translation
terms = {"meta": {"target_lang": "zh", "style": "materials-science", "version": "1.0.0"},
         "terms": [
             {"source": "solid electrolyte interphase", "target": "固态电解质界面膜",
              "locked": True, "pos": "noun", "note": "SEI", "variants": ["SEI"]},
             {"source": "graphite anode", "target": "石墨负极", "locked": True,
              "pos": "noun", "note": "", "variants": []},
             {"source": "capacity retention", "target": "容量保持率", "locked": True,
              "pos": "noun", "note": "", "variants": []},
             {"source": "lithium plating", "target": "析锂", "locked": True,
              "pos": "noun", "note": "", "variants": []},
             {"source": "energy density", "target": "能量密度", "locked": True,
              "pos": "noun", "note": "", "variants": []},
         ]}

good = [
    "锂离子电池退化",
    "锂离子电池（LIBs）广泛应用于电动汽车。容量衰减主要由石墨负极上固态电解质界面膜（SEI）的生长引起。",
    "电池在 3.7 V、25 °C 下循环 500 次。500 次循环后容量保持率为 80.5%，是基线的 2 倍 [3]。",
    "然而，退化不仅由 SEI 生长引起，也由析锂引起。除非控制温度，否则无法避免析锂 [4-6]。",
    "总之，SEI 生长在 45 °C 以下占主导，而析锂在 45 °C 以上占主导。能量密度达到 250 Wh/kg。",
]
# negative case: wrong locked term in last segment + dropped number
bad = list(good)
bad[4] = "总之，SEI 生长在 45 °C 以下占主导，而析锂在 45 °C 以上占主导。功率密度达到很高水平。"


def write_translated(texts, path):
    segs = [{"id": sid, "target_text": txt, "translation_basis": "直译；术语表锁定",
             "terms_used": [], "status": "translated", "note": ""}
            for sid, txt in zip(seg_ids, texts)]
    (path).write_text(json.dumps({"meta": {"target_lang": "zh"}, "segments": segs},
                                 ensure_ascii=False, indent=2), encoding="utf-8")


(WORK / "terminology.json").write_text(json.dumps(terms, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
write_translated(good, WORK / "translated.json")
write_translated(bad, WORK / "translated_bad.json")

# 3a. verify happy path
rc = verify_translation.main([
    "--source", str(WORK / "source.json"),
    "--translated", str(WORK / "translated.json"),
    "--terms", str(WORK / "terminology.json"),
    "--out", str(WORK / "verification.json"),
])
assert rc == 0
v = json.loads((WORK / "verification.json").read_text(encoding="utf-8"))
print("\n[happy] summary:", json.dumps(v["summary"], ensure_ascii=False))
assert v["summary"]["completeness"] == 1.0, "completeness should be 1.0"

# 3b. verify negative path (must catch the terminology error + dropped number)
rc = verify_translation.main([
    "--source", str(WORK / "source.json"),
    "--translated", str(WORK / "translated_bad.json"),
    "--terms", str(WORK / "terminology.json"),
    "--out", str(WORK / "verification_bad.json"),
])
vb = json.loads((WORK / "verification_bad.json").read_text(encoding="utf-8"))
print("\n[bad] summary:", json.dumps(vb["summary"], ensure_ascii=False))
term_fails = [c for c in vb["terminology"]["checks"] if not c.get("pass", True)]
num_fails = [c for c in vb["numbers"]["checks"] if not c.get("pass", True)]
print("[bad] terminology fails:", [(c["term"], c["segments"]) for c in term_fails])
print("[bad] number fails:", [(c["token"], c["segment_id"]) for c in num_fails])
assert term_fails, "verifier should flag the terminology inconsistency"
assert num_fails, "verifier should flag the dropped number 250"

# 4. assemble final contract + bilingual deliverable (happy path)
rc = assemble_result.main([
    "--case-id", "demo-001",
    "--source", str(WORK / "source.json"),
    "--translated", str(WORK / "translated.json"),
    "--terms", str(WORK / "terminology.json"),
    "--verification", str(WORK / "verification.json"),
    "--out", str(WORK / "result.json"),
    "--bilingual-out", str(WORK / "bilingual.md"),
])
assert rc == 0
res = json.loads((WORK / "result.json").read_text(encoding="utf-8"))
print("\n[result] status:", res["status"], "|", res["status_reason"])
print("[result] keys:", sorted(res.keys()))
print("[result] segments:", len(res["segments"]), "| sources:", len(res["sources"]))
assert res["case_id"] == "demo-001"
assert res["status"] == "success"

print("\nALL SELF-TESTS PASSED")
