# -*- coding: utf-8 -*-
"""reading-03 跨页续段合并回归。

验收点（对应任务"追加真实跨页译段"）：
  * 跨页段落（上页末尾无句读、下页首块小写开头）必须合并为一个段，
    并保留跨页出处（pages=[上页, 下页]），不得拆成两个独立段；
  * 跨页续段不得被粘进下页标题（"3. Conclusion" + 小写续段必须分开）；
  * 同页合并的原行为不变（含 bbox 合并、status=reconstructed）；
  * 非续段（上页有句读结尾）仍按页分离锚点。

运行：python -m pytest tests/test_cross_page_continuation.py -v
端到端 PDF 用例需要 PyMuPDF，缺失时自动跳过。
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import extract_source  # noqa: E402


def block(text, page, y0, x0=50, is_heading=False, font_size=10, bold=False):
    return {"id": f"p{page}-b{y0}", "page": page,
            "bbox": [x0, y0, x0 + 200, y0 + 12], "text": text,
            "font_size": font_size, "bold": bold, "italic": False,
            "is_heading": is_heading}


def merge(blocks):
    ordered = extract_source._blocks_in_order(blocks)
    return extract_source._merge_continuations(ordered)


def test_cross_page_paragraph_merges_with_page_span():
    blocks = [
        block("The capacity retention of the lithium-ion battery decreases", 1, 700),
        block("significantly after 500 cycles at 45 °C, reaching only 80.5% "
              "of the initial value [3].", 2, 60),
        block("3. Conclusion", 2, 300, is_heading=True, font_size=14, bold=True),
    ]
    out = merge(blocks)
    assert len(out) == 2, [(o["text"][:40], o.get("pages")) for o in out]
    merged = out[0]
    assert "decreases significantly after 500 cycles" in merged["text"]
    assert merged["page"] == 1
    assert merged["pages"] == [1, 2], "跨页段必须保留跨页出处"
    assert merged["status"] == "reconstructed"
    assert "cross-page" in merged["note"]
    # 标题保持独立
    assert out[1]["text"] == "3. Conclusion"


def test_continuation_not_glued_into_next_page_heading():
    """上页段无句读结尾 + 下页是标题：标题不得吞掉续段，续段保持独立段。"""
    blocks = [
        block("The capacity retention of the lithium-ion battery decreases", 1, 700),
        block("3. Conclusion", 2, 60, is_heading=True, font_size=14, bold=True),
        block("significantly after 500 cycles at 45 °C, reaching only 80.5%.", 2, 100),
    ]
    out = merge(blocks)
    texts = [o["text"] for o in out]
    assert any(t == "3. Conclusion" for t in texts), \
        f"标题必须独立，不得粘入续段: {texts}"
    assert not any("Conclusion significantly" in t for t in texts)


def test_same_page_merge_behavior_unchanged():
    blocks = [
        block("The mixture gains strength because the", 1, 100),
        block("pozzolanic reaction proceeds slowly.", 1, 120),
    ]
    out = merge(blocks)
    assert len(out) == 1
    assert out[0]["pages"] == [1]
    assert out[0]["status"] == "reconstructed"
    assert out[0]["bbox"] == [50, 100, 250, 132]


def test_sentence_end_keeps_separate_page_anchors():
    blocks = [
        block("The mixture gains strength slowly.", 1, 700),
        block("further tests are reported next.", 2, 60),
    ]
    out = merge(blocks)
    assert len(out) == 2, "上页有句读结尾时不得跨页合并"
    assert out[0]["pages"] == [1] and out[1]["pages"] == [2]


def test_first_block_of_page_required_for_cross_page_merge():
    """续段必须位于下页首块；夹在页中段的块不触发跨页合并。"""
    blocks = [
        block("The capacity retention decreases", 1, 700),
        block("2. Methods", 2, 60, is_heading=True, font_size=14, bold=True),
        block("significantly after 500 cycles.", 2, 100),
    ]
    out = merge(blocks)
    assert not any("decreases significantly" in o["text"] for o in out), \
        "非页首块不得触发跨页合并"


@pytest.mark.skipif(not extract_source.detect_engine(), reason="需要 PyMuPDF")
def test_end_to_end_cross_page_pdf(tmp_path):
    """真实双页 PDF：右栏末段跨页续到次页首块，extract_source 应输出单段。"""
    pymupdf = pytest.importorskip("fitz")
    doc = pymupdf.open()
    page1 = doc.new_page(width=595, height=842)
    page1.insert_text((56, 100), "1. Introduction", fontsize=14)
    page1.insert_text(
        (56, 760),
        "The capacity retention of the lithium-ion battery decreases",
        fontsize=10)
    page2 = doc.new_page(width=595, height=842)
    page2.insert_text(
        (56, 60),
        "significantly after 500 cycles at 45 °C, reaching only 80.5% "
        "of the initial value [3].",
        fontsize=10)
    page2.insert_text((56, 200), "3. Conclusion", fontsize=14)
    pdf_path = tmp_path / "crosspage.pdf"
    doc.save(pdf_path)
    doc.close()

    out = tmp_path / "source.json"
    rc = extract_source.main(["--input", str(pdf_path), "--out", str(out)])
    assert rc == 0
    source = json.loads(out.read_text(encoding="utf-8"))
    segs = source["segments"]
    joined = [s for s in segs if "decreases" in s["source_text"]]
    assert len(joined) == 1, [(s["source_text"][:40], s.get("pages")) for s in segs]
    assert "significantly after 500 cycles" in joined[0]["source_text"]
    assert joined[0]["pages"] == [1, 2]
    assert any(s["source_text"].strip() == "3. Conclusion" for s in segs)
