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

The script does no translation. It always reruns the deterministic verifier on
the current in-memory source/translated/terms inputs. The optional external
report is retained for CLI compatibility and consistency auditing only; its
summary or pass flags never determine ``status``. The two deliverables are
staged before publication and existing outputs are rolled back on failure.

Usage
-----
    python scripts/assemble_result.py \
        --case /input/case.json \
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
import os
import re
import shutil
import sys
import tempfile
from hashlib import sha256
from pathlib import Path
from typing import Optional

from case_contract import complete, load
from verify_translation import verify_translation as run_verification

VERSION = "1.1.0"


def _load(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _reports_match(external: dict, actual: dict) -> bool:
    """Compare substantive report content, ignoring only generation time."""
    if not isinstance(external, dict):
        return False
    external_copy = dict(external)
    actual_copy = dict(actual)
    for report in (external_copy, actual_copy):
        meta = report.get("meta")
        if isinstance(meta, dict):
            report["meta"] = {key: value for key, value in meta.items()
                              if key != "generated_at"}
    return external_copy == actual_copy


def _stage_output(path: Path, content: str) -> Path:
    """Write and flush a temporary file beside its final destination."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp",
                                        dir=str(path.parent))
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        try:
            os.close(descriptor)
        except OSError:
            pass
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _publish_pair(payloads: list[tuple[Path, str]]) -> None:
    """Stage both files, then replace them with backup-based rollback.

    A process crash between the two atomic replacements can still leave a
    mixed pair; ordinary write/replace failures are rolled back here.
    """
    staged: dict[Path, Path] = {}
    backups: dict[Path, Path] = {}
    published: list[Path] = []
    preserved_backups: set[Path] = set()
    try:
        for output, content in payloads:
            staged[output] = _stage_output(output, content)
        for output in staged:
            if output.exists():
                descriptor, name = tempfile.mkstemp(prefix=f".{output.name}.",
                                                    suffix=".bak", dir=str(output.parent))
                os.close(descriptor)
                backup = Path(name)
                backups[output] = backup
                shutil.copy2(output, backup)
        for output, temporary in staged.items():
            os.replace(str(temporary), str(output))
            published.append(output)
    except Exception as exc:
        rollback_errors = []
        for output in reversed(published):
            try:
                backup = backups.get(output)
                if backup is None:
                    output.unlink(missing_ok=True)
                else:
                    os.replace(str(backup), str(output))
                    del backups[output]
            except Exception as rollback_exc:
                rollback_errors.append(f"{output}: {rollback_exc}")
                if output in backups:
                    preserved_backups.add(backups[output])
        if rollback_errors:
            raise RuntimeError("publication failed and rollback was incomplete: " +
                               "; ".join(rollback_errors)) from exc
        raise
    finally:
        for temporary in staged.values():
            temporary.unlink(missing_ok=True)
        for backup in backups.values():
            if backup not in preserved_backups:
                backup.unlink(missing_ok=True)


def _derive_status(verification: dict, translated: dict) -> tuple[str, str]:
    summary = verification.get("summary", {})
    required = ("segments_total", "segments_missing", "failed_checks_total", "correspondence_unresolved")
    if any(type(summary.get(field)) is not int for field in required):
        return "partial", "校验报告缺少完整的数值摘要，不能证明当前译文已通过校验"
    if summary["segments_total"] == 0:
        return "partial", "未抽取到可翻译原文，空输入不能视为全部翻译成功"
    seg_statuses = [s.get("status", "translated") for s in translated.get("segments", [])]
    n_uncertain = sum(1 for st in seg_statuses if st in ("uncertain", "partial"))
    n_untranslated = sum(1 for st in seg_statuses if st == "untranslated")
    failed = summary["failed_checks_total"]
    missing = summary["segments_missing"]
    unresolved = summary["correspondence_unresolved"]

    if (missing == 0 and n_untranslated == 0 and n_uncertain == 0 and failed == 0
            and unresolved == 0):
        return "success", "全部段落已翻译，确定性校验无未通过项"
    if n_untranslated == 0 and missing == 0 and n_uncertain == 0:
        return "partial", (f"段落齐全，但有 {failed} 项校验未通过、{unresolved} 项对应关系未决"
                           "（详见 verification）")
    return "partial", (
        f"存在 {missing} 段缺失、{n_untranslated} 段未译、{n_uncertain} 段不确定、"
        f"{failed} 项校验未通过、{unresolved} 项对应关系未决；局限详见 uncertainty / not_reported"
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
    inputs = [Path(path) for path in (args.source, args.translated, args.terms,
                                      args.verification, args.case, args.fields) if path]
    outputs = [Path(args.out), Path(args.bilingual_out)]
    output_keys = [str(path.resolve()).casefold() for path in outputs]
    if len(set(output_keys)) != 2 or any(str(path.resolve()).casefold() in output_keys for path in inputs):
        ap.error("output paths must be distinct from each other and every input file")

    try:
        source = _load(args.source)
        translated = _load(args.translated)
        terms = _load(args.terms)
        external_verification = _load(args.verification)
        case = load(args.case) if args.case else None
        supplied = load(args.fields) if args.fields else None
        protected = {"segments", "terminology", "verification", "sources", "document"}
        if supplied and protected & supplied.keys():
            raise ValueError("--fields cannot override derived evidence fields: " +
                             ", ".join(sorted(protected & supplied.keys())))
        verification = run_verification(
            source, translated, terms,
            input_paths={"source": args.source, "translated": args.translated,
                         "terms": args.terms})
    except Exception as exc:
        print(f"ERROR: cannot read or verify inputs: {exc}", file=sys.stderr)
        return 2

    segments = _build_segments(source, translated, terms)
    status, reason = _derive_status(verification, translated)
    sources = _build_sources(segments)
    fingerprints = external_verification.get("meta", {}).get("input_sha256")
    fingerprint_values = [fingerprints.get(label) if isinstance(fingerprints, dict) else None
                          for label in ("source", "translated", "terms")]
    bound = (external_verification.get("meta", {}).get("verifier") == "translation-verifier"
             and all(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
                     for value in fingerprint_values))
    stale = not bound or any(
        sha256(Path(getattr(args, label)).read_bytes()).hexdigest() != value
        for label, value in zip(("source", "translated", "terms"), fingerprint_values)
    )
    external_mismatch = not _reports_match(external_verification, verification)
    if (stale or external_mismatch) and status == "success":
        status = "partial"
    if stale:
        reason += "。外部校验报告缺少完整输入绑定或对应旧版输入；已针对当前版本重新校验并采用现场结果"
    if external_mismatch:
        reason += "。外部 verification 与当前输入的现场复验报告不一致，已忽略其摘要和通过标记"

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
                        if c.get("type") in ("uncertain_translation", "semantic_review", "correspondence", "source_binding")],
        "not_reported": [s for s in segments if not s["target_text"]],
        "change_records": [
            {"step": "extract_source", "from": "material", "to": "source.json",
             "reason": "确定性抽取段落/术语候选/数字单位引用清单"},
            {"step": "translate", "from": "source.json", "to": "translated.json",
             "reason": "模型逐段翻译，术语表锁定"},
            {"step": "verify", "from": "source.json + translated.json + terminology.json",
             "to": "现场复验报告", "reason": "装配时重跑确定性校验，状态仅采用现场真实结果"},
            {"step": "assemble", "from": "现场复验报告 + verification.json（仅一致性审计）",
             "to": "result.json", "reason": "组装契约输出与双语对照交付物"},
        ],
    }
    if stale:
        result["uncertainty"].append({"type": "stale_verification",
                                      "note": "外部校验报告对应旧版输入或缺少有效绑定；现场复验已完成"})
    if external_mismatch:
        result["uncertainty"].append({
            "type": "external_verification_mismatch",
            "note": "外部报告与当前 source/translated/terms 的现场复验结果不一致；未采用外部 summary/pass",
        })
        result["change_records"].append({
            "step": "audit_external_verification", "from": "verification.json",
            "to": "现场复验报告", "reason": "外部报告不一致，忽略其摘要/通过标记并将状态至少降为 partial",
        })
    if case is not None:
        result = complete(case, result, supplied)

    out = Path(args.out)
    md = Path(args.bilingual_out)
    try:
        _publish_pair([
            (out, json.dumps(result, ensure_ascii=False, indent=2)),
            (md, _build_bilingual_md(segments, terms)),
        ])
    except Exception as exc:
        print(f"ERROR: cannot publish outputs; restored prior outputs where possible: {exc}",
              file=sys.stderr)
        return 1

    print(f"wrote {out} (status={result['status']}) and {md} "
          f"({len(segments)} segments)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
