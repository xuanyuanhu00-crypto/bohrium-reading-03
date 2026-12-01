"""assemble_result.py — assemble the final contract + bilingual deliverable.

Purpose
-------
Merge ``source.json``, ``translated.json``, ``terminology.json`` and
``verification.json`` into:

1. ``/app/output/result.json`` — the runtime contract envelope:
   ``case_id`` + the main result (bilingual segments + locked terminology +
   verification summary) + ``status`` / ``status_reason`` / ``sources`` /
   ``uncertainty`` / ``not_reported`` / ``change_records``.

2. ``<out_dir>/bilingual.md`` — a paragraph-aligned bilingual deliverable for
   human inspection (原文/译文/术语/译法依据 per segment).

The script does no translation and no judgement beyond what the inputs already
contain. ``status`` is derived mechanically from the verification summary and
the per-segment ``status`` flags.

Usage
-----
    python scripts/assemble_result.py \
        --case-id <id> \
        --source /app/work/source.json \
        --translated /app/work/translated.json \
        --terms /app/work/terminology.json \
        --verification /app/work/verification.json \
        --out /app/output/result.json \
        --bilingual-out /app/output/bilingual.md
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
from hashlib import sha256
from pathlib import Path
from typing import Optional

from case_contract import complete, load

VERSION = "1.0.0"


def _load(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _derive_status(verification: dict, translated: dict) -> tuple[str, str]:
    seg_statuses = [s.get("status", "translated") for s in translated.get("segments", [])]
    n_uncertain = sum(1 for st in seg_statuses if st in ("uncertain", "partial"))
    n_untranslated = sum(1 for st in seg_statuses if st == "untranslated")
    failed = verification.get("summary", {}).get("failed_checks_total", 0)
    missing = verification.get("summary", {}).get("segments_missing", 0)

    if missing == 0 and n_untranslated == 0 and n_uncertain == 0 and failed == 0:
        return "success", "全部段落已翻译，确定性校验无未通过项"
    if n_untranslated == 0 and missing == 0 and n_uncertain == 0:
        return "partial", f"段落齐全，但确定性校验有 {failed} 项未通过（详见 verification）"
    return "partial", (
        f"存在 {missing} 段缺失、{n_untranslated} 段未译、{n_uncertain} 段不确定、"
        f"{failed} 项校验未通过；局限详见 uncertainty / not_reported"
    )


def _build_segments(source: dict, translated: dict, terms: dict) -> list[dict]:
    by_id = {s["id"]: s for s in translated.get("segments", [])}
    term_map = {t["source"]: t["target"] for t in terms.get("terms", [])}
    out: list[dict] = []
    for s in source["segments"]:
        t = by_id.get(s["id"])
        target_text = (t or {}).get("target_text", "") or ""
        terms_used = [term_map[k] for k in term_map if k in s["source_text"]]
        out.append({
            "id": s["id"],
            "page": s.get("page"),
            "bbox": s.get("bbox"),
            "section_id": s.get("section_id"),
            "kind": s.get("kind", "body"),
            "source_text": s["source_text"],
            "target_text": target_text,
            "terms_used": terms_used,
            "translation_basis": (t or {}).get("translation_basis", ""),
            "status": (t or {}).get("status", "untranslated"),
            "note": (t or {}).get("note", ""),
        })
    return out


def _build_sources(segments: list[dict]) -> list[dict]:
    """Evidence entries: each translated segment points back to source page/quote."""
    sources: list[dict] = []
    for s in segments:
        if not s["target_text"]:
            continue
        sources.append({
            "field": "segments", "segment_id": s["id"], "page": s["page"],
            "bbox": s["bbox"], "paragraph": s["id"],
            "quote": s["source_text"][:200],
        })
    return sources


def _build_bilingual_md(segments: list[dict], terms: dict) -> str:
    lines: list[str] = ["# 双语对照译文（段落级对齐）", ""]
    lines.append("> 本文件由 assemble_result.py 自动生成；每条译文均带原文定位与译法依据。")
    lines.append("")
    if terms.get("terms"):
        lines.append("## 术语表（锁定译名）")
        lines.append("")
        lines.append("| 原文术语 | 锁定译文 | 词性 | 备注 |")
        lines.append("|---|---|---|---|")
        for t in terms["terms"]:
            lines.append(f"| {t.get('source','')} | {t.get('target','')} | "
                         f"{t.get('pos','')} | {t.get('note','')} |")
        lines.append("")
    lines.append("## 正文（段落级对照）")
    lines.append("")
    for s in segments:
        loc = f"第{s['page']}页" if s["page"] else "文本"
        lines.append(f"### {s['id']}（{loc}，{s['kind']}）")
        lines.append("")
        lines.append(f"**原文**：{s['source_text']}")
        lines.append("")
        if s["target_text"]:
            lines.append(f"**译文**：{s['target_text']}")
        else:
            lines.append(f"**译文**：〔未译〕 {s.get('note','')}")
        lines.append("")
        if s["translation_basis"]:
            lines.append(f"*译法依据*：{s['translation_basis']}")
        if s["terms_used"]:
            lines.append(f"*所用术语*：{'、'.join(s['terms_used'])}")
        lines.append("")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="assemble result.json + bilingual deliverable")
    case_args = ap.add_mutually_exclusive_group(required=True)
    case_args.add_argument("--case-id")
    case_args.add_argument("--case", type=Path)
    ap.add_argument("--fields", type=Path)
    ap.add_argument("--source", required=True)
    ap.add_argument("--translated", required=True)
    ap.add_argument("--terms", required=True)
    ap.add_argument("--verification", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--bilingual-out", required=True)
    args = ap.parse_args(argv)
    if args.fields and not args.case:
        ap.error("--fields requires --case")

    try:
        source = _load(args.source)
        translated = _load(args.translated)
        terms = _load(args.terms)
        verification = _load(args.verification)
        case = load(args.case) if args.case else None
        supplied = load(args.fields) if args.fields else None
    except Exception as exc:
        print(f"ERROR: cannot read inputs: {exc}", file=sys.stderr)
        return 2

    segments = _build_segments(source, translated, terms)
    status, reason = _derive_status(verification, translated)
    sources = _build_sources(segments)
    fingerprints = verification.get("meta", {}).get("input_sha256")
    stale = fingerprints is not None and any(
        sha256(Path(getattr(args, label)).read_bytes()).hexdigest() != fingerprints.get(label)
        for label in ("source", "translated", "terms")
    )
    if stale and status == "success":
        status = "partial"
    if stale:
        reason += "。输入已修改，需针对当前版本重新校验"

    result = {
        "case_id": case["case_id"] if case is not None else args.case_id,
        "status": status,
        "status_reason": reason,
        "meta": {
            "assembler": "translation-assembler", "version": VERSION,
            "target_language": translated.get("meta", {}).get("target_lang", "zh"),
            "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        },
        "document": source.get("document"),
        "terminology": terms.get("terms", []),
        "segments": segments,
        "verification": verification.get("summary", {}),
        "sources": sources,
        "uncertainty": [c for c in verification.get("human_review", [])
                        if c.get("type") in ("uncertain_translation", "semantic_review")],
        "not_reported": [s for s in segments if not s["target_text"]],
        "change_records": [
            {"step": "extract_source", "from": "material", "to": "source.json",
             "reason": "确定性抽取段落/术语候选/数字单位引用清单"},
            {"step": "translate", "from": "source.json", "to": "translated.json",
             "reason": "模型逐段翻译，术语表锁定"},
            {"step": "verify", "from": "translated.json", "to": "verification.json",
             "reason": "确定性校验完整性/术语/数字/单位/引用/否定标记"},
            {"step": "assemble", "from": "verification.json", "to": "result.json",
             "reason": "组装契约输出与双语对照交付物"},
        ],
    }
    if stale:
        result["uncertainty"].append({"type": "stale_verification", "note": "校验报告对应旧版输入"})
    if case is not None:
        result = complete(case, result, supplied)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    md = Path(args.bilingual_out)
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text(_build_bilingual_md(segments, terms), encoding="utf-8")

    print(f"wrote {out} (status={result['status']}) and {md} "
          f"({len(segments)} segments)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
