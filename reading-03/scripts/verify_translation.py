"""verify_translation.py — deterministic translation verification.

Purpose
-------
Compare ``source.json`` (from extract_source.py), ``translated.json`` (the
model's bilingual output) and ``terminology.json`` (the locked terminology
table) and produce ``verification.json``: a machine-checkable report plus a
human-review checklist.

What is checked deterministically
---------------------------------
1. Completeness     — every translatable source segment has a target segment,
                     no duplicate or orphan target segments.
2. Terminology      — each locked source term must appear, in every segment that
                     contains it, as its locked target string (exact match).
3. Numbers          — numbers detected in the source must appear in the target
                     (exact match; ranges/uncertainty are normalized).
4. Units            — unit tokens detected in the source must appear in the
                     target (units usually stay in Latin script in a Chinese
                     target, so exact token match is the honest check).
5. Citations        — citation markers ([1], [3-5], (Author, 2020)) must be
                     preserved in the target.
6. Formula markers  — segments whose source contains LaTeX/formula markers must
                     keep those markers in the target.
7. Negation markers — a coarse count of negation/restriction markers in the
                     source vs. target; this is heuristic and reported honestly.

What is NOT checked (reported for human review)
-----------------------------------------------
- Referent resolution, semantic negation scope, causality/concession fidelity.
- Translation fluency/idiomaticity.
- Terminology false negatives (terms the extractor missed).

The verification report is deterministic and repeatable; it never invents a
translation and never judges a translation "correct" beyond the token-level
checks above.

Usage
-----
    python scripts/verify_translation.py \
        --source /app/work/source.json \
        --translated /app/work/translated.json \
        --terms /app/work/terminology.json \
        --out /app/work/verification.json
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
from pathlib import Path
from typing import Optional

VERSION = "1.0.0"

_TRANSLATABLE_KINDS = {"title", "heading", "body", "caption", "abstract", "reference", "other"}

_NUM_RE = re.compile(
    r"(?<![\w.])[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?:[-–—]\d+(?:\.\d+)?)?"
    r"(?:\s*(?:±|×)\s*\d+(?:\.\d+)?)?(?![\w.])"
)
_UNIT_RE = re.compile(
    r"(?:°C|°F|°K|wt%|vol%|mol%|at%|ppm|ppb|%)"                       # symbol units (no \b)
    r"|\b(?:kWh|MWh|Wh|eV|keV|MeV|GeV|mmol|μmol|nmol|"
    r"mA|μA|nA|mV|μV|kV|MW|kW|mW|μW|nW|GHz|MHz|kHz|Hz|"
    r"GPa|MPa|kPa|hPa|Pa|kJ|mJ|μJ|nJ|kcal|cal|"
    r"kg|mg|μg|ng|nm|μm|mm|cm|km|mL|μL|nL|"
    r"mM|μM|nM|pM|min|ms|μs|ns)\b"
    r"|(?<=[\d.])\s*(?:V|A|W|g|L|J|K|C|Ω|s|m|h)\b"                    # bare units in numeric context
)
_CITE_RE = re.compile(
    r"(?:\[(?:[0-9]+(?:[,\s-]+[0-9]+)*)\](?:\s*\[(?:[0-9]+(?:[,\s-]+[0-9]+)*)\])*)"
    r"|(?:\([A-Z][A-Za-z'\-]+(?:\s+et\s+al\.?)?\s*,\s*\d{4}[a-z]?(?:;\s*[^)]*)*\))"
)
_FORMULA_MARK = re.compile(r"[$\\]|\b(?:frac|sum|int|lim|sqrt|begin\{equation|align)\b")

_EN_NEG = re.compile(
    r"\b(?:not|no|never|neither|nor|without|cannot|can't|fail(?:s|ed|ure)?|"
    r"absent|absence|lack(?:s|ing|ed)?|exclude[sd]?|except|unless|only|solely|"
    r"merely|barely|restrict(?:s|ed)?|limit(?:s|ed)?|rather than|instead of|"
    r"contrary|despite|although|though|whereas|however|yet|unable|unlikely|"
    r"insufficient|negligible|neglect|impossible|prohibit[sd]?|preclude[sd]?)\b",
    re.IGNORECASE,
)
_ZH_NEG = re.compile(
    r"(?:不|无|未|非|否|没有|并非|并非如此|除非|除[^，。]{0,8}外|仅|只|只不过|"
    r"仅限于|不能|无法|未能|不会|并未|而非|而不是|而|但|然而|尽管|虽然|却|反而|"
    r"不足|缺乏|忽略|排除|禁止|不可能|不太可能|几乎不)"
)


def _norm_num(s: str) -> str:
    return re.sub(r"\s+", "", s).replace("−", "-").replace("–", "-").replace("—", "-")


def _load(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _target_by_id(translated: dict) -> dict[str, dict]:
    return {s["id"]: s for s in translated.get("segments", [])}


def check_completeness(source: dict, by_id: dict) -> dict:
    src_segs = [s for s in source["segments"] if s.get("kind", "body") in _TRANSLATABLE_KINDS]
    missing = [s["id"] for s in src_segs if s["id"] not in by_id]
    translated_ids = list(by_id.keys())
    orphans = [i for i in translated_ids if i not in {s["id"] for s in src_segs}]
    dupes = sorted({i for i in translated_ids if translated_ids.count(i) > 1})
    total = len(src_segs)
    present = total - len(missing)
    return {
        "segments_total": total, "segments_translated": present,
        "segments_missing": missing, "segments_orphan": orphans,
        "segments_duplicate": dupes,
        "completeness": (present / total) if total else 1.0,
    }


def check_terminology(source: dict, by_id: dict, terms: dict) -> dict:
    locked = [t for t in terms.get("terms", []) if t.get("locked")]
    results: list[dict] = []
    consistent = 0
    inconsistent = 0
    for t in locked:
        src = t["source"]
        tgt = t["target"]
        segs_with = [s["id"] for s in source["segments"] if
                     re.search(r"(?<![A-Za-z])" + re.escape(src) + r"(?![A-Za-z])",
                               s["source_text"], re.IGNORECASE)]
        for sid in segs_with:
            if sid not in by_id:
                continue
            target_text = by_id[sid].get("target_text", "") or ""
            found = tgt in target_text
            results.append({
                "type": "terminology", "term": src, "expected": tgt,
                "found": [tgt] if found else [],
                "segments": [sid], "pass": found,
                "note": "" if found else f"术语未按锁定译名「{tgt}」出现",
            })
            if found:
                consistent += 1
            else:
                inconsistent += 1
    # Also flag locked terms that never appear in any segment (dead entries).
    for t in locked:
        src = t["source"]
        used = any(re.search(r"(?<![A-Za-z])" + re.escape(src) + r"(?![A-Za-z])",
                             s["source_text"], re.IGNORECASE) for s in source["segments"])
        if not used:
            results.append({
                "type": "terminology_unused", "term": src, "expected": t["target"],
                "found": [], "segments": [], "pass": True,
                "note": "锁定术语在原文中未出现（术语表冗余项）",
            })
    return {
        "terminology_consistent": consistent,
        "terminology_inconsistent": inconsistent,
        "checks": results,
    }


def _token_preservation(source: dict, by_id: dict, regex, name: str,
                        normalize=None) -> dict:
    """Generic token-preservation check: tokens matched in source must appear
    (normalized) in the corresponding target segment."""
    checks: list[dict] = []
    missing = 0
    present = 0
    for s in source["segments"]:
        if s.get("kind", "body") not in _TRANSLATABLE_KINDS or s["id"] not in by_id:
            continue
        target_text = by_id[s["id"]].get("target_text", "") or ""
        for m in regex.finditer(s["source_text"]):
            tok = m.group(0)
            norm = normalize(tok) if normalize else tok
            tgt_norm = normalize(target_text) if normalize else target_text
            ok = norm in tgt_norm
            checks.append({
                "type": name, "token": tok, "segment_id": s["id"], "pass": ok,
                "note": "" if ok else f"{name} 未在译文中保留",
            })
            if ok:
                present += 1
            else:
                missing += 1
    return {f"{name}_preserved": present, f"{name}_missing": missing,
            "checks": checks}


def check_negation(source: dict, by_id: dict) -> dict:
    """Coarse negation/restriction presence check. Heuristic, reported honestly."""
    en_total = 0
    zh_total = 0
    per_seg: list[dict] = []
    for s in source["segments"]:
        if s.get("kind", "body") not in _TRANSLATABLE_KINDS or s["id"] not in by_id:
            continue
        n_en = len(_EN_NEG.findall(s["source_text"]))
        if n_en == 0:
            continue
        en_total += n_en
        target_text = by_id[s["id"]].get("target_text", "") or ""
        n_zh = len(_ZH_NEG.findall(target_text))
        zh_total += n_zh
        per_seg.append({
            "type": "negation",
            "segment_id": s["id"], "source_markers": n_en,
            "target_markers": n_zh, "pass": n_zh >= 1,
            "note": "" if n_zh >= 1 else "原文含否定/限定标记，译文中未检出对应标记（需人工复核）",
        })
    missing = sum(1 for c in per_seg if not c["pass"])
    present = len(per_seg) - missing
    return {
        "negation_preserved": present, "negation_missing": missing,
        "source_markers_total": en_total, "target_markers_total": zh_total,
        "checks": per_seg,
        "note": "否定/限定为启发式计数，语义范围与指代需人工复核",
    }


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="deterministic translation verification")
    ap.add_argument("--source", required=True)
    ap.add_argument("--translated", required=True)
    ap.add_argument("--terms", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    try:
        source = _load(args.source)
        translated = _load(args.translated)
        terms = _load(args.terms)
    except Exception as exc:
        print(f"ERROR: cannot read inputs: {exc}", file=sys.stderr)
        return 2

    by_id = _target_by_id(translated)
    completeness = check_completeness(source, by_id)
    terminology = check_terminology(source, by_id, terms)
    numbers = _token_preservation(source, by_id, _NUM_RE, "number", _norm_num)
    units = _token_preservation(source, by_id, _UNIT_RE, "unit")
    citations = _token_preservation(source, by_id, _CITE_RE, "citation")
    formulas = _token_preservation(source, by_id, _FORMULA_MARK, "formula_marker")
    negation = check_negation(source, by_id)

    all_checks = (terminology["checks"] + numbers["checks"] + units["checks"] +
                  citations["checks"] + formulas["checks"] + negation["checks"])
    failed = [c for c in all_checks if not c.get("pass", True)]

    summary = {
        "segments_total": completeness["segments_total"],
        "segments_translated": completeness["segments_translated"],
        "segments_missing": len(completeness["segments_missing"]),
        "completeness": completeness["completeness"],
        "terminology_consistent": terminology["terminology_consistent"],
        "terminology_inconsistent": terminology["terminology_inconsistent"],
        "numbers_preserved": numbers["number_preserved"],
        "numbers_missing": numbers["number_missing"],
        "units_preserved": units["unit_preserved"],
        "units_missing": units["unit_missing"],
        "citations_preserved": citations["citation_preserved"],
        "citations_missing": citations["citation_missing"],
        "formula_markers_preserved": formulas["formula_marker_preserved"],
        "formula_markers_missing": formulas["formula_marker_missing"],
        "negation_preserved": negation["negation_preserved"],
        "negation_missing": negation["negation_missing"],
        "failed_checks_total": len(failed),
    }

    report = {
        "meta": {
            "verifier": "translation-verifier", "version": VERSION,
            "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        },
        "summary": summary,
        "completeness": completeness,
        "terminology": {"consistent": terminology["terminology_consistent"],
                        "inconsistent": terminology["terminology_inconsistent"],
                        "checks": terminology["checks"]},
        "numbers": {"preserved": numbers["number_preserved"],
                    "missing": numbers["number_missing"],
                    "checks": numbers["checks"]},
        "units": {"preserved": units["unit_preserved"],
                  "missing": units["unit_missing"], "checks": units["checks"]},
        "citations": {"preserved": citations["citation_preserved"],
                      "missing": citations["citation_missing"],
                      "checks": citations["checks"]},
        "formulas": {"preserved": formulas["formula_marker_preserved"],
                     "missing": formulas["formula_marker_missing"],
                     "checks": formulas["checks"]},
        "negation": negation,
        "human_review": [c for c in failed if c["type"] in
                         ("negation", "terminology")] +
                        [{"type": "semantic_review", "note":
                          "指代对象、否定语义范围、因果与让步关系、术语漏检项需人工复核"}],
        "not_auto_checkable": [
            "referent resolution", "semantic negation scope",
            "causality/concession fidelity", "translation fluency",
            "terminology false negatives",
        ],
    }

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {out}: completeness={summary['completeness']:.2f}, "
          f"failed_checks={summary['failed_checks_total']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
