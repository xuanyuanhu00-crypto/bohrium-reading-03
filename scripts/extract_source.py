"""extract_source.py — deterministic source extraction for literature translation.

Purpose
-------
Turn the case's source material (a paper PDF, a plain-text file, or a Markdown
file) into ``source.json``: an ordered list of translation units ("segments",
usually paragraphs) with page/bbox provenance, a section hierarchy, and a
deterministic inventory the translator must preserve — terminology candidates,
numbers, units, citations, formulas and figure/table captions.

This file does **no translation and no language understanding**. It only reads
the material and records, in reading order, what text exists and which
machine-checkable tokens (numbers, units, citation markers) occur where. The
actual translation and the terminology decisions are the model's job; this
script gives them a stable, traceable substrate to translate against and verify
against.

Usage
-----
    python scripts/extract_source.py --input paper.pdf --out /app/work/source.json
    python scripts/extract_source.py --input paper.txt --out source.json
    python scripts/extract_source.py --input material.md  --out source.json

Input kinds
-----------
- ``.pdf``   -> PyMuPDF (fitz). If it cannot be imported, the script reports a clear error; the
  SKILL.md fallback uses the harness pdf-text-tool and feeds text through the
  plain-text path.
- ``.txt`` / ``.md`` / anything else -> read as UTF-8 text, paragraphs split on
  blank lines (or line wraps when no blank lines exist).

Reading order
-------------
Single-column pages are read top-to-bottom. Two-column pages are read left
column first (with full-width spanners such as title/abstract inserted at their
vertical position), then the right column. Adjacent same-page fragments may be
merged and marked ``reconstructed``. Page boundaries preserve separate anchors.

Output contract
---------------
See ``resources/result.schema.json`` (``source`` object). Top-level fields:

- ``meta``          extractor name/version/engine/page_count/source_lang
- ``document``      title / authors / doi / abstract / page_count (best effort)
- ``sections[]``    id / title / level / page / segment_ids
- ``segments[]``    id / page / bbox / section_id / kind / para_index /
                    source_text / char_count / status / note
- ``terminology_candidates[]``  term / count / segments / sample_context
- ``numbers_units[]``           value / unit / segment_id / context
- ``citations[]``               marker / segment_id / context
- ``formulas[]``                id / segment_id / text
- ``captions[]``                id / segment_id / kind / text
- ``warnings[]``

Every segment carries ``id`` + ``page`` + ``bbox`` so any translated segment can
be traced back to the original. Unreadable material is recorded as a warning,
never invented.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
from pathlib import Path
from typing import Iterable, Optional

VERSION = "1.0.0"

# --------------------------------------------------------------------------- #
# Engine detection
# --------------------------------------------------------------------------- #

def detect_engine() -> Optional[str]:
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf
        except ImportError:
            return None
    return "pymupdf" if callable(getattr(pymupdf, "open", None)) else None


# --------------------------------------------------------------------------- #
# PDF block extraction (PyMuPDF reference implementation)
# --------------------------------------------------------------------------- #

def _span_flags(flags: int) -> dict:
    # PyMuPDF span flags: 1=superscript, 2=italic, 16=bold.
    return {"bold": bool(flags & 16), "italic": bool(flags & 2)}


def extract_pdf_blocks(path: str) -> tuple[list[dict], int, dict]:
    """Return (blocks, page_count, page_sizes). Blocks carry bbox + font."""
    engine = detect_engine()
    if engine == "pymupdf":
        try:
            import pymupdf
        except ImportError:
            import fitz as pymupdf
        doc = pymupdf.open(path)
        blocks: list[dict] = []
        sizes: dict[int, dict] = {}
        block_no = 0
        for page_no, page in enumerate(doc, start=1):
            r = page.rect
            sizes[page_no] = {"width": r.width, "height": r.height}
            for blk in page.get_text("dict").get("blocks", []):
                if blk.get("type") != 0:  # text blocks only
                    continue
                spans = [sp for line in blk.get("lines", [])
                         for sp in line.get("spans", [])]
                if not spans:
                    continue
                text = "\n".join(
                    "".join(sp.get("text", "") for sp in line.get("spans", []))
                    for line in blk.get("lines", [])
                )
                if not text.strip():
                    continue
                x0 = min(sp["bbox"][0] for sp in spans)
                y0 = min(sp["bbox"][1] for sp in spans)
                x1 = max(sp["bbox"][2] for sp in spans)
                y1 = max(sp["bbox"][3] for sp in spans)
                ss = sorted(sp.get("size", 0) or 0 for sp in spans)
                size = ss[len(ss) // 2] if ss else None
                bold = any(_span_flags(sp.get("flags", 0))["bold"] for sp in spans)
                italic = any(_span_flags(sp.get("flags", 0))["italic"] for sp in spans)
                block_no += 1
                blocks.append({
                    "id": f"p{page_no}-b{block_no}", "page": page_no,
                    "bbox": [x0, y0, x1, y1], "text": text,
                    "font_size": size, "bold": bold, "italic": italic,
                })
        pc = doc.page_count
        doc.close()
        return blocks, pc, sizes
    raise RuntimeError(
        f"PDF engine {engine or 'none'} is not implemented for extraction; "
        "install PyMuPDF, or use the SKILL.md harness pdf-text-tool fallback."
    )


# --------------------------------------------------------------------------- #
# Reading order (column-aware, trimmed from the reading-01 layout layer)
# --------------------------------------------------------------------------- #

def _median(vals: Iterable[float]) -> Optional[float]:
    s = sorted(v for v in vals if v is not None)
    return s[len(s) // 2] if s else None


def _page_reading_order(blocks: list[dict]) -> list[dict]:
    """Order one page's blocks: single column by (y0,x0); two columns
    left-then-right with full-width spanners merged into the left flow."""
    if not blocks:
        return []
    body = blocks
    # Column detection: find a central vertical gap spanning >=50% text height.
    x0 = min(b["bbox"][0] for b in body)
    x1 = max(b["bbox"][2] for b in body)
    top = min(b["bbox"][1] for b in body)
    bottom = max(b["bbox"][3] for b in body)
    extent = max(bottom - top, 1e-6)
    spans = sorted((b["bbox"][0], b["bbox"][2]) for b in body)
    merged: list[list[float]] = []
    for lo, hi in spans:
        if merged and lo <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    gaps = [(merged[i][1], merged[i + 1][0]) for i in range(len(merged) - 1)
            if merged[i + 1][0] > merged[i][1]]
    gutter = None
    for g0, g1 in gaps:
        w = g1 - g0
        if w < 12.0 or w < 0.04 * (x1 - x0):
            continue
        left = [b for b in body if b["bbox"][2] <= g0]
        right = [b for b in body if b["bbox"][0] >= g1]
        if not left or not right:
            continue
        l_span = (max(b["bbox"][3] for b in left) - min(b["bbox"][1] for b in left)) / extent
        r_span = (max(b["bbox"][3] for b in right) - min(b["bbox"][1] for b in right)) / extent
        if l_span >= 0.5 and r_span >= 0.5:
            gutter = (g0, g1)
            break
    if gutter is None:
        return sorted(body, key=lambda b: (b["bbox"][1], b["bbox"][0]))

    g0, g1 = gutter
    spans_gutter = lambda b: b["bbox"][0] < g0 - 1.0 and b["bbox"][2] > g1 + 1.0
    spanners = [b for b in body if spans_gutter(b)]
    left = [b for b in body if b["bbox"][2] <= g0]
    right = [b for b in body if b["bbox"][0] >= g1]
    ordered = sorted(left + spanners, key=lambda b: (b["bbox"][1], b["bbox"][0]))
    ordered += sorted(right, key=lambda b: (b["bbox"][1], b["bbox"][0]))
    return ordered


def _blocks_in_order(blocks: list[dict]) -> list[dict]:
    ordered: list[dict] = []
    for page in sorted({b["page"] for b in blocks}):
        ordered.extend(_page_reading_order([b for b in blocks if b["page"] == page]))
    # Mark first/last block of each page for cross-page continuation detection.
    pages = [b["page"] for b in ordered]
    for i, b in enumerate(ordered):
        b["_is_first_of_page"] = i == 0 or pages[i - 1] != b["page"]
        b["_is_last_of_page"] = i == len(ordered) - 1 or pages[i + 1] != b["page"]
    return ordered


# --------------------------------------------------------------------------- #
# Segmentation & continuation merge
# --------------------------------------------------------------------------- #

_SENTENCE_END = re.compile(r"[.!?;:)]\s*$")


def _is_headingish(block: dict) -> bool:
    """Heading hint: font-size flag or numbered/known-title pattern. A real
    heading must never absorb a continuation fragment."""
    if block.get("is_heading"):
        return True
    text = block["text"].strip()
    if _HEADING_RE.match(text):
        return True
    return text.lower().rstrip(".") in _KNOWN_TITLES


def _merge_continuations(ordered: list[dict]) -> list[dict]:
    """Merge continuation fragments (same-page or cross-page) with page-span
    provenance.

    A block is merged into the previous fragment only when ALL hold:
      * the previous fragment is not a heading (headings never absorb text);
      * the previous fragment does not end with sentence-final punctuation;
      * the current block starts lowercase and is not itself a heading;
      * either both are on the same page, or the current block is the first
        block of its page and the previous fragment ended at the last block of
        the immediately preceding page (cross-page continuation).

    Cross-page merges keep ``page`` as the first page and add ``pages`` with the
    ordered physical pages; ``bbox`` covers the first fragment and the note
    records the span. Blocks that cannot be merged keep separate page anchors.
    """
    out: list[dict] = []
    for b in ordered:
        if out:
            prev = out[-1]
            same_page = prev["page"] == b["page"]
            last_page = prev.get("pages", [prev["page"]])[-1]
            cross_page = (b["page"] == last_page + 1
                          and prev.get("_is_last_of_page", False)
                          and b.get("_is_first_of_page", False))
            if (same_page or cross_page) \
                    and not _is_headingish(prev) \
                    and not _SENTENCE_END.search(prev["text"].rstrip()) \
                    and b["text"][:1].islower() and not _is_headingish(b):
                prev["text"] = prev["text"].rstrip() + " " + b["text"].lstrip()
                prev["status"] = "reconstructed"
                if cross_page:
                    prev.setdefault("pages", [prev["page"]]).append(b["page"])
                    prev["note"] = ("merged cross-page continuation, pages %s"
                                    % prev["pages"])
                else:
                    prev["bbox"] = [min(prev["bbox"][0], b["bbox"][0]),
                                    min(prev["bbox"][1], b["bbox"][1]),
                                    max(prev["bbox"][2], b["bbox"][2]),
                                    max(prev["bbox"][3], b["bbox"][3])]
                    prev["note"] = "merged continuation on the same page"
                # merged fragment now ends at this block's position
                prev["_is_last_of_page"] = b.get("_is_last_of_page", False)
                continue
        out.append(dict(b, status="exact", note=""))
    # Remove helper flags; normalize pages to ordered physical page list.
    for frag in out:
        frag.pop("_is_first_of_page", None)
        frag.pop("_is_last_of_page", None)
        if not frag.get("pages"):
            frag["pages"] = [frag["page"]]
    return out


# --------------------------------------------------------------------------- #
# Section / kind detection
# --------------------------------------------------------------------------- #

_HEADING_RE = re.compile(
    r"^\s*(?:(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.(\d+))?\.?|[A-Z]{1,3}\.)\s+"
)
_KNOWN_TITLES = {
    "abstract", "introduction", "conclusion", "conclusions", "references",
    "acknowledgment", "acknowledgements", "appendix", "results", "discussion",
    "methods", "methodology", "experimental", "related work", "background",
}


def _tag_segments(segments: list[dict], blocks: list[dict]) -> None:
    sizes = [b.get("font_size") for b in blocks if b.get("font_size")]
    median = _median(sizes)
    max_size = max(sizes) if sizes else None
    for seg in segments:
        # Recover font metadata from the first contributing block by text prefix.
        src = next((b for b in blocks if b["text"].strip().startswith(
            seg["source_text"].strip()[:20])), None)
        fs = src.get("font_size") if src else None
        bold = bool(src.get("bold")) if src else False
        text = seg["source_text"].strip()
        low = text.lower().rstrip(".")
        m = _HEADING_RE.match(text)
        if low in _KNOWN_TITLES:
            seg["kind"] = "heading"; seg["note"] = "level=1"
        elif m:
            seg["kind"] = "heading"
            dots = [g for g in m.groups() if g is not None]
            seg["note"] = f"level={max(1, len(dots))}"
        elif fs is not None and median is not None and fs >= median * 1.15 and len(text) <= 120:
            if max_size is not None and fs == max_size and bold:
                seg["kind"] = "title"; seg["note"] = "level=0"
            else:
                seg["kind"] = "heading"; seg["note"] = "level=1"
        elif re.match(r"^Fig(?:ure)?\.?\s+\d+", text, re.I) or \
                re.match(r"^Table\.?\s+\d+", text, re.I) or \
                re.match(r"^Scheme\.?\s+\d+", text, re.I):
            seg["kind"] = "caption"
        elif low.startswith("abstract") and len(text) < 120:
            seg["kind"] = "heading"; seg["note"] = "level=1"
        else:
            seg["kind"] = "body"


def _build_sections(segments: list[dict]) -> list[dict]:
    sections: list[dict] = []
    stack: list[tuple[int, dict]] = []
    for seg in segments:
        if seg["kind"] == "heading":
            try:
                level = int((seg["note"] or "level=1").split("=", 1)[1].split(";")[0])
            except Exception:
                level = 1
            while stack and stack[-1][0] >= level:
                stack.pop()
            parent = stack[-1][1]["id"] if stack else None
            sec = {"id": f"sec-{len(sections) + 1}", "title": seg["source_text"].strip(),
                   "level": level, "page": seg["page"], "segment_ids": []}
            if parent:
                pass
            sections.append(sec)
            stack.append((level, sec))
        elif stack:
            stack[-1][1]["segment_ids"].append(seg["id"])
    return sections


# --------------------------------------------------------------------------- #
# Deterministic inventory: terminology / numbers / units / citations / formulas
# --------------------------------------------------------------------------- #

_STOP = {
    "the", "and", "for", "with", "that", "this", "are", "was", "were", "have",
    "has", "from", "our", "their", "these", "those", "which", "such", "more",
    "also", "can", "may", "not", "all", "its", "but", "been", "than", "into",
    "about", "based", "both", "however", "between", "using", "used", "first",
    "second", "third", "results", "methods", "introduction", "conclusion",
    "figure", "table", "section", "fig", "table", "figs", "tables", "study",
    "journal", "vol", "doi", "copyright", "reserved", "rights",
}

_ACRONYM_RE = re.compile(r"\b[A-Z]{2,6}\b")
_TITLECASE_RE = re.compile(
    r"\b(?:[A-Z][a-z0-9]+(?:-[A-Z][a-z0-9]+)*(?:\s+|\s+and\s+|/)){1,3}"
    r"[A-Z][a-z0-9]+(?:-[A-Z][a-z0-9]+)*\b"
)
_TECH_SUFFIX_RE = re.compile(
    r"\b(?:[A-Za-z]+(?:ation|isation|ization|icity|olysis|lysis|ogenesis|"
    r"ophilicity|phobicity|philic|phobic|oxide|dioxide|sulfide|carbide|nitride|"
    r"ase|zyme|ene|yne|ium|gene|yte|ode|omer|"
    r"electrolyte|electrode|cathode|anode|catalyst|membrane|battery|alloy|"
    r"composite|coating|substrate|interface|interphase|defect|vacancy|doping|"
    r"synthesis|characterization|efficiency|conductivity|resistivity|"
    r"capacity|voltage|resistance|diffusion|corrosion|degradation|retention)s?)\b",
    re.IGNORECASE,
)


def _term_candidates(text: str, seg_id: str, counter: dict, contexts: dict,
                     seg_of_term: dict) -> None:
    seen: set[str] = set()
    for m in _ACRONYM_RE.finditer(text):
        t = m.group(0)
        if t not in _STOP and t not in seen:
            seen.add(t)
            counter[t] = counter.get(t, 0) + 1
            contexts.setdefault(t, text[max(0, m.start() - 40):m.end() + 40])
            seg_of_term.setdefault(t, []).append(seg_id)
    for m in _TITLECASE_RE.finditer(text):
        t = m.group(0).strip()
        words = [w for w in t.split() if w.lower() not in _STOP]
        if len(words) < 2:
            continue
        # Skip sentence-initial single capitalized word followed by lowercase run.
        if m.start() == 0 or text[m.start() - 1] in ".!?":
            continue
        if t not in seen:
            seen.add(t)
            counter[t] = counter.get(t, 0) + 1
            contexts.setdefault(t, text[max(0, m.start() - 40):m.end() + 40])
            seg_of_term.setdefault(t, []).append(seg_id)
    for m in _TECH_SUFFIX_RE.finditer(text):
        t = m.group(0)
        if len(t) < 4 or t.lower() in _STOP or t in seen:
            continue
        seen.add(t)
        counter[t] = counter.get(t, 0) + 1
        contexts.setdefault(t, text[max(0, m.start() - 40):m.end() + 40])
        seg_of_term.setdefault(t, []).append(seg_id)


_NUM_RE = re.compile(
    r"(?<![\w.])[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?:[-–—]\d+(?:\.\d+)?)?"
    r"(?:\s*(?:±|×)\s*\d+(?:\.\d+)?)?(?![\w.])"
)
_UNIT_RE = re.compile(
    r"\b(?:°C|°F|kWh|MWh|Wh|eV|keV|MeV|GeV|mol|mmol|μmol|nmol|"
    r"mA|μA|nA|mV|μV|kV|MW|kW|mW|μW|nW|GHz|MHz|kHz|Hz|"
    r"GPa|MPa|kPa|hPa|Pa|kJ|mJ|μJ|nJ|J|kcal|cal|"
    r"kg|mg|μg|ng|nm|μm|mm|cm|km|mL|μL|nL|L|"
    r"M|mM|μM|nM|pM|min|h|s|ms|μs|ns|%|ppm|ppb|wt%|vol%)\b"
)
_CITE_RE = re.compile(
    r"(?:\[(?:[0-9]+(?:[,\s-]+[0-9]+)*)\](?:\s*\[(?:[0-9]+(?:[,\s-]+[0-9]+)*)\])*)"
    r"|(?:\([A-Z][A-Za-z'\-]+(?:\s+et\s+al\.?)?\s*,\s*\d{4}[a-z]?(?:;\s*[^)]*)*\))"
)
_FORMULA_HINT_RE = re.compile(r"[$\\]|\b(?:frac|sum|int|lim|sqrt|begin\{equation|align)\b")
_CAPTION_RE = re.compile(
    r"^(Fig(?:ure)?\.?\s+\d+[a-z]?|Table\.?\s+\d+[a-z]?|Scheme\.?\s+\d+[a-z]?)\b",
    re.IGNORECASE,
)


def _build_inventory(segments: list[dict]) -> dict:
    counter: dict[str, int] = {}
    contexts: dict[str, str] = {}
    seg_of_term: dict[str, list[str]] = {}
    numbers_units: list[dict] = []
    citations: list[dict] = []
    formulas: list[dict] = []
    captions: list[dict] = []
    fid = 0
    for seg in segments:
        text = seg["source_text"]
        _term_candidates(text, seg["id"], counter, contexts, seg_of_term)
        for m in _NUM_RE.finditer(text):
            num = m.group(0).strip()
            tail = text[m.end():m.end() + 40].strip()
            unit = None
            um = re.match(r"^\s*([°μA-Za-z%][°μA-Za-z%]*)", tail)
            if um:
                unit = um.group(1)
            numbers_units.append({
                "value": num, "unit": unit, "segment_id": seg["id"],
                "context": text[max(0, m.start() - 30):m.end() + 30],
            })
        for m in _CITE_RE.finditer(text):
            citations.append({
                "marker": m.group(0), "segment_id": seg["id"],
                "context": text[max(0, m.start() - 30):m.end() + 30],
            })
        if _FORMULA_HINT_RE.search(text):
            fid += 1
            formulas.append({"id": f"formula-{fid}", "segment_id": seg["id"],
                             "text": text})
        cm = _CAPTION_RE.match(text.strip())
        if cm:
            captions.append({
                "id": f"cap-{len(captions) + 1}", "segment_id": seg["id"],
                "kind": "figure" if cm.group(1).lower().startswith(("fig", "scheme"))
                        else "table", "text": text.strip(),
            })

    terminology = [
        {"term": t, "count": c, "segments": seg_of_term.get(t, []),
         "sample_context": contexts.get(t, "")}
        for t, c in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    return {
        "terminology_candidates": terminology,
        "numbers_units": numbers_units,
        "citations": citations,
        "formulas": formulas,
        "captions": captions,
    }


# --------------------------------------------------------------------------- #
# Plain-text input
# --------------------------------------------------------------------------- #

def _read_text(path: str) -> list[dict]:
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    # Paragraphs: blank-line separated when present, else single-line wraps.
    parts = re.split(r"\n\s*\n", text)
    if len(parts) == 1:
        parts = [ln for ln in text.splitlines() if ln.strip()]
    segs: list[dict] = []
    for i, p in enumerate(parts):
        p = p.strip()
        if not p:
            continue
        segs.append({
            "id": f"txt-{i + 1}", "page": None, "bbox": None, "section_id": None,
            "kind": "body", "para_index": i + 1, "source_text": p,
            "char_count": len(p), "status": "exact", "note": "",
            "font_size": None, "bold": False, "italic": False,
        })
    return segs


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="deterministic source extraction for translation")
    ap.add_argument("--input", required=True, help="PDF / txt / md source path")
    ap.add_argument("--out", required=True, help="output source.json path")
    ap.add_argument("--source-lang", default="en", help="source language tag (default en)")
    args = ap.parse_args(argv)

    warnings: list[dict] = []
    page_count = 0
    page_sizes: dict = {}
    engine: Optional[str] = None
    raw_blocks: list[dict] = []

    if args.input.lower().endswith(".pdf"):
        engine = detect_engine()
        if engine != "pymupdf":
            print("ERROR: no usable PDF engine (need PyMuPDF). Use the SKILL.md "
                  "harness pdf-text-tool fallback and re-run with a .txt file.",
                  file=sys.stderr)
            return 2
        try:
            raw_blocks, page_count, page_sizes = extract_pdf_blocks(args.input)
        except Exception as exc:
            print(f"ERROR: PDF extraction failed: {exc}", file=sys.stderr)
            return 3
        ordered = _blocks_in_order(raw_blocks)
        # Carry heading-ness hint into continuation merge.
        med = _median(b["font_size"] for b in raw_blocks)
        for b in ordered:
            fs = b.get("font_size")
            b["is_heading"] = bool(
                fs and med and fs >= med * 1.15 and len(b["text"].strip()) <= 120)
        segments = [
            {"id": f"seg-{i}", "page": block["page"], "pages": block["pages"],
             "bbox": block["bbox"],
             "section_id": None, "kind": "body", "para_index": i,
             "source_text": block["text"], "char_count": len(block["text"]),
             "status": block["status"], "note": block["note"]}
            for i, block in enumerate(_merge_continuations(ordered), start=1)
        ]
        _tag_segments(segments, raw_blocks)
    else:
        engine = "text"
        segments = _read_text(args.input)

    # Assign section_id to every segment.
    sections = _build_sections(segments)
    for sec in sections:
        for sid in sec["segment_ids"]:
            for s in segments:
                if s["id"] == sid:
                    s["section_id"] = sec["id"]
    # Untagged segments (before first heading) get no section.
    inventory = _build_inventory(segments)

    document = {
        "title": next((s["source_text"].strip() for s in segments
                       if s["kind"] == "title"), None),
        "authors": None, "doi": None, "abstract": None, "page_count": page_count,
    }
    source = {
        "meta": {
            "extractor": "translation-source-extractor", "version": VERSION,
            "engine": engine, "page_count": page_count,
            "source_lang": args.source_lang,
            "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        },
        "document": document,
        "sections": sections,
        "segments": segments,
        "terminology_candidates": inventory["terminology_candidates"],
        "numbers_units": inventory["numbers_units"],
        "citations": inventory["citations"],
        "formulas": inventory["formulas"],
        "captions": inventory["captions"],
        "warnings": warnings,
    }

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(source, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {out}: {len(segments)} segments, "
          f"{len(inventory['terminology_candidates'])} term candidates, "
          f"{len(inventory['numbers_units'])} numbers, engine={engine}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
