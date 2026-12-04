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

8. Correspondence   — ordered numeric mappings in respectively/分别 sentences
                      and cell positions in parseable pipe tables.

What is NOT checked (reported for human review)
-----------------------------------------------
- Referent resolution, semantic negation scope, causality/concession fidelity.
- Translation fluency/idiomaticity.
- Terminology false negatives (terms the extractor missed).
- Semantic roles in free word order and tables without recoverable rows/columns.

The verification report is deterministic and repeatable; it never invents a
translation and never judges a translation "correct" beyond the explicit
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
from collections import Counter
from hashlib import sha256
import datetime
import json
import re
import sys
from pathlib import Path
from typing import Optional

VERSION = "1.2.0"

_TRANSLATABLE_KINDS = {"title", "heading", "body", "caption", "abstract", "reference", "other"}

_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_.+−-])[−+-]?\d+(?:\.\d+)?(?:[eE][−+-]?\d+)?"
    r"(?:\s*[-–—−]\s*\d+(?:\.\d+)?)?(?:\s*(?:±|×)\s*\d+(?:\.\d+)?)?(?!\d|\.\d)"
)
_NAMED_UNIT = (
    r"°\s*[CFK]|℃|℉|(?:wt|vol|mol|at)\s*%|%|ppm|ppb|"
    r"(?:kWh|MWh|Wh|eV|keV|MeV|GeV|mmol|[μµ]mol|nmol|"
    r"mAh|Ah|mA|[μµ]A|nA|mV|[μµ]V|kV|MW|kW|mW|[μµ]W|nW|GHz|MHz|kHz|Hz|"
    r"GPa|MPa|kPa|hPa|Pa|kJ|mJ|[μµ]J|nJ|kcal|cal|"
    r"kg|mg|[μµ]g|ng|nm|[μµ]m|mm|cm|km|mL|[μµ]L|nL|"
    r"mM|[μµ]M|nM|pM|min|ms|[μµ]s|ns)(?![A-Za-z])"
)
_BARE_UNIT = r"(?:V|A|W|g|L|J|K|C|Ω|s|m|h|d)(?![A-Za-z])"
_UNIT_RE = re.compile(r"(?<![A-Za-z])(?:" + _NAMED_UNIT + r")|(?<=\d)\s*" + _BARE_UNIT)
_QUANTITY_RE = re.compile(
    rf"(?P<value>{_NUM_RE.pattern})\s*(?P<unit>{_NAMED_UNIT}|{_BARE_UNIT})"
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


def _norm_unit(s: str) -> str:
    return re.sub(r"\s+", "", s).replace("℃", "°C").replace("℉", "°F").replace("µ", "μ")


def _load(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _target_by_id(translated: dict) -> dict[str, dict]:
    return {s["id"]: s for s in translated.get("segments", [])}


def check_completeness(source: dict, by_id: dict, translated: dict) -> dict:
    src_segs = [s for s in source["segments"] if s.get("kind", "body") in _TRANSLATABLE_KINDS]
    source_ids = {s["id"] for s in src_segs}
    missing = [s["id"] for s in src_segs if not (by_id.get(s["id"], {}).get("target_text") or "").strip()]
    translated_ids = Counter(s["id"] for s in translated.get("segments", []))
    orphans = sorted(translated_ids.keys() - source_ids)
    dupes = sorted(identity for identity, count in translated_ids.items() if count > 1)
    total = len(src_segs)
    present = total - len(missing)
    return {
        "segments_total": total, "segments_translated": present,
        "segments_missing": missing, "segments_orphan": orphans,
        "segments_duplicate": dupes,
        "completeness": (present / total) if total else 1.0,
    }


def source_term_pattern(names):
    return re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(map(re.escape, names))
                      + r")(?![A-Za-z0-9])", re.IGNORECASE)


def source_term_names(term):
    return [term["source"], *(value for value in term.get("variants", [])
                              if isinstance(value, str) and value.strip())]


def check_terminology(source: dict, by_id: dict, terms: dict) -> dict:
    locked = [t for t in terms.get("terms", []) if t.get("locked")]
    results: list[dict] = []
    consistent = 0
    inconsistent = 0
    for t in locked:
        src = t["source"]
        tgt = t["target"]
        names = source_term_names(t)
        src_pattern = source_term_pattern(names)
        full_pattern = source_term_pattern([src])
        applicable = [s for s in source["segments"] if src_pattern.search(s["source_text"])]
        short_forms = [v for v in names[1:] if re.fullmatch(r"[A-Z][A-Z0-9-]{1,11}", v)]
        for segment in applicable:
            sid = segment["id"]
            if sid not in by_id:
                continue
            target_text = by_id[sid].get("target_text", "") or ""
            source_text = segment["source_text"]
            retained = [form for form in short_forms
                        if re.search(r"(?<![A-Za-z0-9])" + re.escape(form) + r"(?![A-Za-z0-9])", source_text)
                        and re.search(r"(?<![A-Za-z0-9])" + re.escape(form) + r"(?![A-Za-z0-9])", target_text)]
            found = [tgt] if tgt and tgt in target_text else (retained if not full_pattern.search(source_text) else [])
            results.append({
                "type": "terminology", "term": src, "expected": tgt,
                "found": found,
                "segments": [sid], "pass": bool(found),
                "note": "" if found else f"术语未按锁定译名「{tgt}」出现",
            })
            if found:
                consistent += 1
            else:
                inconsistent += 1
        if not applicable:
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


def _token_preservation(source: dict, by_id: dict, regex, name: str, normalize=None, *, check_added=False) -> dict:
    """Generic token-preservation check: tokens matched in source must appear
    (normalized) in the corresponding target segment."""
    checks: list[dict] = []
    added = 0
    missing = 0
    present = 0
    canonical = normalize or (lambda match: match.group(0))
    for s in source["segments"]:
        if s.get("kind", "body") not in _TRANSLATABLE_KINDS or s["id"] not in by_id:
            continue
        target_text = by_id[s["id"]].get("target_text", "") or ""
        inventory = Counter(canonical(m) for m in regex.finditer(target_text))
        for m in regex.finditer(s["source_text"]):
            tok = m.group(0)
            norm = canonical(m)
            ok = inventory[norm] > 0
            inventory[norm] -= 1
            checks.append({
                "type": name, "token": tok, "segment_id": s["id"], "pass": ok,
                "note": "" if ok else f"{name} 未在译文中保留",
            })
            if ok:
                present += 1
            else:
                missing += 1
        if check_added:
            for token, count in (+inventory).items():
                added += count
                checks.append({"type": f"{name}_added", "token": token, "count": count,
                               "segment_id": s["id"], "pass": False,
                               "note": "译文新增了原段没有的数值，请核对或移至译注"})
    result = {f"{name}_preserved": present, f"{name}_missing": missing, "checks": checks}
    if check_added:
        result[f"{name}_added"] = added
    return result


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


_COMPARATOR_RE = re.compile(r"([<>≤≥≈])\s*(\d+(?:\.\d+)?)")
# 各方向可接受的中文/符号译法；反向词表用于显式检出方向翻转。
_COMPARATOR_ZH = {
    ">": (["超过", "大于", "高于", "多于", "突破"], ["小于", "低于", "不足", "少于", "不到"]),
    "<": (["小于", "低于", "不足", "少于", "不到"], ["超过", "大于", "高于", "多于"]),
    "≥": (["不低于", "至少", "不少于", "不小于"], ["不超过", "至多", "最多", "不高于"]),
    "≤": (["不超过", "至多", "最多", "不高于"], ["不低于", "至少", "不少于"]),
    "≈": (["约", "大约", "近似"], []),
}
_COMPARATOR_SYM = {
    ">": [">"], "<": ["<"], "≥": ["≥", ">="], "≤": ["≤", "<="], "≈": ["≈", "~"],
}


def check_comparators(source: dict, by_id: dict) -> dict:
    """比较符（>/< /≥/≤/≈）方向保真：原文 `>80%` 译作 `小于80%` 必须判失败。

    译文可用同向符号或同向中文词；同值句内出现反向词/反向符号判失败，
    既无同向也无反向标记时同样失败（比较关系丢失）。
    """
    checks: list[dict] = []
    for segment in source["segments"]:
        sid = segment["id"]
        if segment.get("kind", "body") not in _TRANSLATABLE_KINDS or sid not in by_id:
            continue
        target_text = by_id[sid].get("target_text", "") or ""
        target_sentences = _target_sentences(target_text)
        for m in _COMPARATOR_RE.finditer(segment["source_text"]):
            symbol, value = m.group(1), _norm_num(m.group(2))
            accepted, reversed_words = _COMPARATOR_ZH[symbol]
            symbols = _COMPARATOR_SYM[symbol]
            hit_sentence = next(
                (t for t in target_sentences if value in t.replace(",", "")), None)
            if hit_sentence is None:
                # 数值本身缺失由 number/quantity 检查报告，这里不重复计失败
                checks.append({"type": "comparator", "token": m.group(0),
                               "segment_id": sid, "pass": True, "checked": False,
                               "note": "对应数值未在译文检出，比较符检查跳过（见数值检查）"})
                continue
            normalized = hit_sentence.replace(",", "")
            has_accepted = any(w in normalized for w in accepted + symbols)
            opp_symbols = {"<": ">", ">": "<", "≥": "≤", "≤": "≥"}.get(symbol)
            has_reversed = (any(w in normalized for w in reversed_words)
                            or (opp_symbols is not None and opp_symbols in normalized
                                and not any(s in normalized for s in symbols)))
            if has_reversed:
                checks.append({"type": "comparator", "token": m.group(0),
                               "segment_id": sid, "pass": False, "checked": True,
                               "note": f"比较方向翻转：原文 {m.group(0)}，译文同值句含反向标记"})
            elif has_accepted:
                checks.append({"type": "comparator", "token": m.group(0),
                               "segment_id": sid, "pass": True, "checked": True,
                               "note": ""})
            else:
                checks.append({"type": "comparator", "token": m.group(0),
                               "segment_id": sid, "pass": False, "checked": True,
                               "note": f"比较关系丢失：原文 {m.group(0)}，译文同值句无比较标记"})
    failed = [c for c in checks if not c["pass"]]
    return {"comparator_preserved": len(checks) - len(failed),
            "comparator_missing": len(failed), "checks": checks}


def _quantity_records(text: str) -> list[dict]:
    """Return quantities in textual order, retaining value/unit pairing."""
    return [
        {"value": _norm_num(m["value"]), "unit": _norm_unit(m["unit"]),
         "token": m.group(0), "start": m.start()}
        for m in _QUANTITY_RE.finditer(text)
    ]


def _source_sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n{2,}", text) if s.strip()]


def _target_sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[。！？；])|\n+", text) if s.strip()]


def _mapping_by_condition(records: list[dict], condition_unit: str,
                          value_unit: str) -> dict[str, str]:
    conditions = [r for r in records if r["unit"] == condition_unit]
    values = [r for r in records if r["unit"] == value_unit]
    if len(conditions) < 2 or len(conditions) != len(values):
        return {}
    return {c["value"]: v["value"] for c, v in zip(conditions, values)}


def check_respectively(source: dict, by_id: dict) -> list[dict]:
    """Check ordered quantity mappings in respectively/分别 sentences.

    The check is deliberately limited to quantities carrying units. It detects
    permutations even when every individual number is still present. A missing
    marker or an unsupported sentence shape remains a human-review item rather
    than being called correct by this check.
    """
    checks: list[dict] = []
    for segment in source["segments"]:
        sid = segment["id"]
        if sid not in by_id:
            continue
        target_text = by_id[sid].get("target_text", "") or ""
        target_sentences = _target_sentences(target_text)
        for source_sentence in _source_sentences(segment["source_text"]):
            if not re.search(r"\brespectively\b", source_sentence, re.IGNORECASE):
                continue
            source_records = _quantity_records(source_sentence)
            source_counts = Counter(r["unit"] for r in source_records)
            repeated_units = {u for u, n in source_counts.items() if n >= 2}
            if not repeated_units:
                continue
            source_inventory = Counter((r["value"], r["unit"]) for r in source_records)
            candidates = []
            for target_sentence in target_sentences:
                target_records = _quantity_records(target_sentence)
                target_inventory = Counter((r["value"], r["unit"]) for r in target_records)
                if all(target_inventory[k] >= n for k, n in source_inventory.items()):
                    candidates.append((target_sentence, target_records))
            if not candidates:
                checks.append({
                    "type": "correspondence", "subtype": "respectively",
                    "segment_id": sid, "pass": True, "checked": False,
                    "source_sentence": source_sentence,
                    "note": "未定位数值与单位齐全的对应译句；顺序对应需人工复核",
                })
                continue
            target_sentence, target_records = candidates[0]
            mismatches = []
            pair_checked = False
            units = list(dict.fromkeys(r["unit"] for r in source_records
                                       if r["unit"] in repeated_units))
            for i, condition_unit in enumerate(units):
                for value_unit in units[i + 1:]:
                    source_conditions = [r for r in source_records if r["unit"] == condition_unit]
                    source_values = [r for r in source_records if r["unit"] == value_unit]
                    if max(r["start"] for r in source_conditions) >= min(r["start"] for r in source_values):
                        continue
                    source_map = _mapping_by_condition(
                        source_records, condition_unit, value_unit)
                    target_map = _mapping_by_condition(
                        target_records, condition_unit, value_unit)
                    if not source_map or source_map.keys() != target_map.keys():
                        continue
                    pair_checked = True
                    for condition, source_value in source_map.items():
                        target_value = target_map[condition]
                        if source_value != target_value:
                            mismatches.append({
                                "condition": condition,
                                "condition_unit": condition_unit,
                                "value_unit": value_unit,
                                "source_value": source_value,
                                "target_value": target_value,
                            })
            if not pair_checked:
                checks.append({
                    "type": "correspondence", "subtype": "respectively",
                    "segment_id": sid, "pass": True, "checked": False,
                    "source_sentence": source_sentence,
                    "target_sentence": target_sentence,
                    "note": "未能恢复两个有序数值列表的配对；需人工复核",
                })
                continue
            checks.append({
                "type": "correspondence", "subtype": "respectively",
                "segment_id": sid, "pass": not mismatches, "checked": True,
                "source_sentence": source_sentence,
                "target_sentence": target_sentence,
                "source_quantities": [r["token"] for r in source_records],
                "target_quantities": [r["token"] for r in target_records],
                "mismatches": mismatches,
                "note": "；".join(
                    f"{m.get('condition') or '有序列表'} {m.get('condition_unit') or ''}: "
                    f"原文 {m['source_value']}，译文 {m['target_value']}"
                    for m in mismatches
                ) if mismatches else "有序数值对应一致",
            })
    return checks


def _pipe_tables(text: str) -> list[dict]:
    """Parse contiguous pipe tables; return headers and positioned rows."""
    tables: list[dict] = []
    block: list[str] = []

    def flush() -> None:
        if not block:
            return
        rows = [[cell.strip() for cell in line.strip().strip("|").split("|")]
                for line in block]
        rows = [row for row in rows
                if not all(re.fullmatch(r":?-{3,}:?", cell or "") for cell in row)]
        if len(rows) >= 2 and len(rows[0]) >= 2:
            width = len(rows[0])
            if all(len(row) == width for row in rows):
                tables.append({"headers": rows[0], "rows": rows[1:]})
        block.clear()

    for line in text.splitlines():
        if line.count("|") >= 2:
            block.append(line)
        else:
            flush()
    flush()
    return tables


def _single_number(cell: str) -> Optional[str]:
    matches = list(_NUM_RE.finditer(cell))
    return _norm_num(matches[0].group(0)) if len(matches) == 1 else None


def check_tables(source: dict, by_id: dict) -> list[dict]:
    """Compare numeric cells by row/column in structurally preserved tables."""
    checks: list[dict] = []
    for segment in source["segments"]:
        sid = segment["id"]
        if sid not in by_id:
            continue
        source_tables = _pipe_tables(segment["source_text"])
        if not source_tables:
            continue
        target_tables = _pipe_tables(by_id[sid].get("target_text", "") or "")
        for index, source_table in enumerate(source_tables):
            if index >= len(target_tables):
                checks.append({
                    "type": "correspondence", "subtype": "table",
                    "segment_id": sid, "table_index": index,
                    "pass": False, "checked": True,
                    "mismatches": [], "note": "原文可解析表格在译文中缺失或行列结构不可解析",
                })
                continue
            target_table = target_tables[index]
            mismatches = []
            if len(source_table["rows"]) != len(target_table["rows"]):
                mismatches.append({"row": None, "column": None,
                                   "source_value": len(source_table["rows"]),
                                   "target_value": len(target_table["rows"])})
            for row_index, source_row in enumerate(source_table["rows"]):
                if row_index >= len(target_table["rows"]):
                    break
                target_row = target_table["rows"][row_index]
                for col_index, source_cell in enumerate(source_row):
                    if col_index >= len(target_row):
                        continue
                    target_cell = target_row[col_index]
                    source_quantities = _quantity_records(source_cell)
                    target_quantities = _quantity_records(target_cell)
                    if len(source_quantities) == 1 and len(target_quantities) == 1:
                        source_quantity = source_quantities[0]
                        target_quantity = target_quantities[0]
                        if (source_quantity["value"], source_quantity["unit"]) != (
                                target_quantity["value"], target_quantity["unit"]):
                            mismatches.append({
                                "row": source_row[0], "row_index": row_index,
                                "column": source_table["headers"][col_index],
                                "column_index": col_index,
                                "source_value": source_quantity["value"],
                                "target_value": target_quantity["value"],
                                "source_unit": source_quantity["unit"],
                                "target_unit": target_quantity["unit"],
                            })
                        continue
                    source_value = _single_number(source_cell)
                    if source_value is None:
                        continue
                    target_value = _single_number(target_cell)
                    if source_value != target_value:
                        mismatches.append({
                            "row": source_row[0], "row_index": row_index,
                            "column": source_table["headers"][col_index],
                            "column_index": col_index,
                            "source_value": source_value, "target_value": target_value,
                        })
            checks.append({
                "type": "correspondence", "subtype": "table",
                "segment_id": sid, "table_index": index,
                "pass": not mismatches, "checked": True,
                "mismatches": mismatches,
                "note": "；".join(
                    f"行 {m.get('row')}、列 {m.get('column')}: "
                    f"原文 {m['source_value']}，译文 {m['target_value']}"
                    for m in mismatches
                ) if mismatches else "表格数值的行列位置一致",
            })
    return checks


def segment_digest(segment):
    return sha256(segment["source_text"].encode("utf-8")).hexdigest()


def stale_source_segments(source, by_id):
    return {segment["id"] for segment in source["segments"]
            if (target := by_id.get(segment["id"])) and "source_sha256" in target
            and target["source_sha256"] != segment_digest(segment)}


def verify_translation(source: dict, translated: dict, terms: dict, *,
                       input_paths: Optional[dict[str, str]] = None) -> dict:
    """Return a fresh deterministic report for the supplied in-memory inputs.

    ``input_paths`` is optional and, when supplied, binds the report to the
    exact source/translated/terms file bytes.  The CLI and other scripts use
    the same function so an assembler need not trust a serialized report.
    """
    by_id = _target_by_id(translated)
    completeness = check_completeness(source, by_id, translated)
    terminology = check_terminology(source, by_id, terms)
    numbers = _token_preservation(source, by_id, _NUM_RE, "number",
                                  lambda m: _norm_num(m.group(0)), check_added=True)
    units = _token_preservation(source, by_id, _UNIT_RE, "unit", lambda m: _norm_unit(m.group(0)))
    quantities = _token_preservation(source, by_id, _QUANTITY_RE, "quantity",
                                     lambda m: (_norm_num(m["value"]), _norm_unit(m["unit"])))
    citations = _token_preservation(source, by_id, _CITE_RE, "citation")
    formulas = _token_preservation(source, by_id, _FORMULA_MARK, "formula_marker")
    negation = check_negation(source, by_id)
    comparators = check_comparators(source, by_id)
    correspondence = check_respectively(source, by_id) + check_tables(source, by_id)

    stale = sorted(stale_source_segments(source, by_id))
    source_binding = [{"type": "source_binding", "segment_id": key, "pass": False,
                       "reason": "source segment changed after translation"} for key in stale]
    all_checks = (terminology["checks"] + numbers["checks"] + units["checks"] +
                  quantities["checks"] + citations["checks"] + formulas["checks"] +
                  negation["checks"] + comparators["checks"] + correspondence + source_binding)
    failed = [c for c in all_checks if not c.get("pass", True)]

    summary = {
        "segments_total": completeness["segments_total"],
        "segments_translated": completeness["segments_translated"],
        "segments_missing": len(completeness["segments_missing"]),
        "segments_duplicate": len(completeness["segments_duplicate"]),
        "segments_orphan": len(completeness["segments_orphan"]),
        "completeness": completeness["completeness"],
        "terminology_consistent": terminology["terminology_consistent"],
        "terminology_inconsistent": terminology["terminology_inconsistent"],
        "numbers_preserved": numbers["number_preserved"],
        "numbers_missing": numbers["number_missing"],
        "numbers_added": numbers["number_added"],
        "units_preserved": units["unit_preserved"],
        "units_missing": units["unit_missing"],
        "quantities_preserved": quantities["quantity_preserved"],
        "quantities_missing": quantities["quantity_missing"],
        "citations_preserved": citations["citation_preserved"],
        "citations_missing": citations["citation_missing"],
        "formula_markers_preserved": formulas["formula_marker_preserved"],
        "formula_markers_missing": formulas["formula_marker_missing"],
        "negation_preserved": negation["negation_preserved"],
        "negation_missing": negation["negation_missing"],
        "comparators_preserved": comparators["comparator_preserved"],
        "comparators_missing": comparators["comparator_missing"],
        "correspondence_checked": sum(bool(c.get("checked")) for c in correspondence),
        "correspondence_unresolved": sum(not c.get("checked", True) for c in correspondence),
        "correspondence_failed": sum(not c.get("pass", True) for c in correspondence),
        "source_empty": not bool(source.get("segments")),
        "stale_source_segments": len(stale),
        "failed_checks_total": (len(failed) + len(completeness["segments_duplicate"]) +
                                len(completeness["segments_orphan"]) + int(not bool(source.get("segments")))),
    }

    report = {
        "meta": {
            "verifier": "translation-verifier", "version": VERSION,
            "input_sha256": ({label: sha256(Path(input_paths[label]).read_bytes()).hexdigest()
                              for label in ("source", "translated", "terms")}
                             if input_paths is not None else {}),
            "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        },
        "summary": summary,
        "completeness": completeness,
        "terminology": {"consistent": terminology["terminology_consistent"],
                        "inconsistent": terminology["terminology_inconsistent"],
                        "checks": terminology["checks"]},
        "numbers": {"preserved": numbers["number_preserved"],
                    "missing": numbers["number_missing"],
                    "added": numbers["number_added"],
                    "checks": numbers["checks"]},
        "units": {"preserved": units["unit_preserved"],
                  "missing": units["unit_missing"], "checks": units["checks"]},
        "quantities": quantities,
        "citations": {"preserved": citations["citation_preserved"],
                      "missing": citations["citation_missing"],
                      "checks": citations["checks"]},
        "formulas": {"preserved": formulas["formula_marker_preserved"],
                     "missing": formulas["formula_marker_missing"],
                     "checks": formulas["checks"]},
        "negation": negation,
        "comparators": comparators,
        "source_binding": source_binding,
        "correspondence": {
            "checked": summary["correspondence_checked"],
            "failed": summary["correspondence_failed"],
            "checks": correspondence,
            "note": "覆盖 respectively/分别 的有序数值配对及可解析管道表格的行列位置；其他语义角色仍需人工复核",
        },
        "human_review": [c for c in failed if c["type"] in
                         ("negation", "terminology", "correspondence", "source_binding")] +
                        [c for c in correspondence if not c.get("checked", True)] +
                        [{"type": "semantic_review", "note":
                          "指代对象、否定语义范围、因果与让步关系、术语漏检项及未覆盖的自由语序/表格对应需人工复核"}],
        "not_auto_checkable": [
            "referent resolution", "semantic negation scope",
            "causality/concession fidelity", "translation fluency",
            "terminology false negatives", "free-order semantic roles",
            "correspondence in tables without recoverable rows/columns",
        ],
    }

    return report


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
        report = verify_translation(
            source, translated, terms,
            input_paths={"source": args.source, "translated": args.translated,
                         "terms": args.terms})
    except Exception as exc:
        print(f"ERROR: cannot read or verify inputs: {exc}", file=sys.stderr)
        return 2

    summary = report["summary"]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {out}: completeness={summary['completeness']:.2f}, "
          f"failed_checks={summary['failed_checks_total']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
