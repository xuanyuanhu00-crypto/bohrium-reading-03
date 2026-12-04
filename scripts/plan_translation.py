"""Write a compact work index and source-ordered translation batches."""

import argparse
import json
from pathlib import Path

from verify_translation import (_TRANSLATABLE_KINDS, check_terminology, segment_digest, source_term_names,
                                source_term_pattern, stale_source_segments)


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def build_batches(source, translated, limit, terms=None):
    translated_rows = translated.get("segments", [])
    targets = {segment["id"]: segment for segment in translated_rows}
    if len(targets) != len(translated_rows):
        raise ValueError("Duplicate target segment ID")
    completed = {
        segment["id"] for segment in translated_rows
        if segment.get("status", "translated") == "translated"
        and (segment.get("target_text") or "").strip()
    }
    repairs = {}
    stale = stale_source_segments(source, targets)
    completed.difference_update(stale)
    if terms:
        for item in check_terminology(source, targets, terms)["checks"]:
            if not item["pass"]:
                for identity in item["segments"]:
                    repairs.setdefault(identity, []).append(item["term"])
        completed.difference_update(repairs)
    batches = []
    current = []
    size = 0
    previous, previous_target = "", ""
    seen = set()
    for segment in source["segments"]:
        if segment.get("kind", "body") not in _TRANSLATABLE_KINDS:
            continue
        identity = segment["id"]
        if identity in seen:
            raise ValueError(f"Duplicate source segment: {identity}")
        seen.add(identity)
        text = segment["source_text"]
        if identity not in completed:
            if current and size + len(text) > limit:
                batches.append(current)
                current, size = [], 0
            item = {key: segment[key] for key in ("id", "source_text", "page", "pages", "kind", "section_path")
                    if key in segment}
            item["source_sha256"] = segment_digest(segment)
            if identity in stale:
                item["source_changed"] = True
            if not current and previous:
                item["previous_source_tail"] = previous[-220:]
                if previous_target:
                    item["previous_target_tail"] = previous_target[-220:]
            if identity in repairs:
                item["terminology_to_recheck"] = repairs[identity]
            current.append(item)
            size += len(text)
        previous = text
        previous_target = targets[identity]["target_text"] if identity in completed else ""
    if current:
        batches.append(current)
    return batches, len(seen & completed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--translated", type=Path)
    parser.add_argument("--terms", type=Path, help="current locked glossary; reopen translations with terminology errors")
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--max-chars", type=int, default=3500)
    args = parser.parse_args()
    if args.max_chars <= 0:
        parser.error("--max-chars must be positive")
    source = load(args.source)
    translated = load(args.translated) if args.translated else {}
    terms = load(args.terms) if args.terms else {}
    batches, completed = build_batches(source, translated, args.max_chars, terms)
    locked = [(term, source_term_pattern(source_term_names(term))) for term in terms.get("terms", [])
              if term.get("locked")]
    labels = [f"batch-{number:04}.json" for number in range(1, len(batches) + 1)]
    inputs = {path.resolve() for path in (args.source, args.translated, args.terms) if path}
    if any((args.out_dir / name).resolve() in inputs for name in ["index.json", *labels]):
        parser.error("batch files must differ from the input files")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    index = []
    for name, segments in zip(labels, batches):
        chars = sum(len(segment["source_text"]) for segment in segments)
        item = {"file": name, "segment_ids": [segment["id"] for segment in segments],
                "source_characters": chars, "oversized_segment": chars > args.max_chars}
        batch = {"segments": segments}
        if args.terms:
            batch["locked_terms"] = [term for term, pattern in locked
                                     if any(pattern.search(segment["source_text"]) for segment in segments)]
        (args.out_dir / name).write_text(json.dumps(batch, ensure_ascii=False) + "\n",
                                         encoding="utf-8")
        index.append(item)
    (args.out_dir / "index.json").write_text(json.dumps({"batches": index, "completed_segments": completed},
                                                       ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
