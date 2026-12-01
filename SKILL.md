---
name: literature-translator
description: >
  Translate a scientific paper (PDF or text) into a target language as
  paragraph-aligned bilingual output with locked terminology and traceable
  provenance. Use when a task requires translating a paper, an abstract, or a
  specified section while preserving terminology consistency, paragraph
  completeness, numbers/units/formulas/citations, and requiring every
  translated segment to point back to the source. Do not use for summarization,
  paraphrasing, question answering, or scientific interpretation; this skill
  translates the source text itself, not a rewrite.
---

# 文献翻译（段落级双语对照，术语锁定，可核验）

把一篇（或一个明确段落区间的）真实科研文献翻译成可用的双语对照结果，而不是只给大意或改写。所有结构、分段、术语清单、数字/单位/引用清单和校验都由确定性脚本完成；只有"翻译本身"和"术语译名决策"由模型完成。

## 何时使用

- 任务要求翻译论文、摘要、某一节或全文，输出目标语言译文；
- 要求保留术语一致性、段落完整性、数字/单位/公式/引用编号；
- 要求每条译文能指回原文的具体段落与句子。

**不要**用于：摘要概括、改写、问答、科学含义解读。本 Skill 翻译的是原文文字本身。

## 输入

- `/input/case.json`：含 `case_id` 与材料路径；
- `/input/task.md`：含任务要求、目标语言、`output_contract` 字段名；
- 实际材料：论文 PDF（或 `.txt`/`.md` 文本）。**读实际文件**，不要凭材料标签猜测内容。

## 输出

- `/app/output/result.json`：契约输出（含 `output_contract` 全部字段 + `case_id` + 状态/证据/不确定性/变更记录）；
- `/app/output/bilingual.md`：段落级双语对照交付物（供人工检查）。

## 工作流（按顺序执行，确定性步骤先做）

> **路径约定**：下文 `scripts/...` 指本 Skill 安装目录下的脚本（评测环境通常为 `/skills/weekly-skill/scripts/...`）。请用该**绝对路径**调用（如 `python /skills/weekly-skill/scripts/extract_source.py ...`），不要依赖当前工作目录。三个脚本互不依赖、无需彼此 import。

1. **读题**：读 `/input/case.json` 与 `task.md`，取得 `case_id`、材料路径、目标语言（默认英→中）、以及 `task.md` 声明的 `output_contract` 字段名。
2. **抽取**（0 次模型请求）：
   ```bash
   python scripts/extract_source.py --input <material> --out /app/work/source.json
   ```
   得到：有序段落（`segments[]`，含 `page`/`bbox`/`kind`）、章节树、术语候选、数字/单位、引用标记、公式标记、图/表题注清单。
3. **建术语表**：审阅 `terminology_candidates`，为每个（或高价值）术语给出**唯一锁定译名**，写入 `/app/work/terminology.json`：
   ```json
   {"terms": [{"source": "Lithium-ion battery", "target": "锂离子电池",
               "locked": true, "pos": "noun", "note": "全篇统一", "variants": ["Li-ion battery"]}]}
   ```
   锁定的译名在标题、摘要、正文、图注、结论中**必须一致**。同一概念的不同写法（全称/缩写）归并到同一条目，用 `variants` 记录。
4. **分段翻译**：按 `source.json` 的 `segments[]` 顺序逐段翻译（长文可每请求翻译多段以省预算）。每段必须：
   - 携带本节标题 + 上一段结尾作为上下文（解决跨段指代）；
   - 强制使用 `terminology.json` 的锁定译名；
   - **保留**段落边界与编号，不合并、不拆散、不遗漏、不重复；
   - **原样保留**数字、单位（拉丁字母）、公式（`$...$`/LaTeX）、引用标记（`[n]`/`(Author, Year)`）、图/表编号；
   - 准确处理：指代对象（代词必要时还原为具体名词）、否定与限定（not/only/unless/except/without → 不/仅/除非/除…外/没有，保持作用范围）、因果与让步（because/thus/however/although/whereas → 因为/因此/然而/尽管/而，保持方向）。
   写入 `/app/work/translated.json`：
   ```json
   {"meta": {"target_lang": "zh"}, "segments": [
     {"id": "seg-1", "target_text": "译文", "translation_basis": "直译；术语表锁定",
      "terms_used": ["锂离子电池"], "status": "translated", "note": ""}]}
   ```
   读不出的段、无法确定的译文：`status` 标 `uncertain` 或 `untranslated`，`note` 写明原因，**不猜不补**。
5. **校验**（0 次模型请求）：
   ```bash
   python scripts/verify_translation.py \
     --source /app/work/source.json --translated /app/work/translated.json \
     --terms /app/work/terminology.json --out /app/work/verification.json
   ```
   产出：完整性、术语一致性、数字/单位/引用/公式保留、否定标记的确定性检查结果 + 人工复核清单。
6. **修复**：对未通过的检查项，改 `translated.json`（术语不一致→改回锁定译名；数字/单位/引用缺失→补回；段落缺失→补译），重跑步骤 5 直到关键项通过。
7. **组装**：
   ```bash
   python scripts/assemble_result.py \
     --case-id <case_id> --source /app/work/source.json \
     --translated /app/work/translated.json --terms /app/work/terminology.json \
     --verification /app/work/verification.json \
     --out /app/output/result.json --bilingual-out /app/output/bilingual.md
   ```
8. **收口**：装配时优先传 `--case /input/case.json`。案例字段名与默认字段不同或需要额外回答时，把对应业务值写到 JSON 对象，再以 `--fields` 重跑。运行 `python scripts/case_contract.py /input/case.json /app/output/result.json`。复查数值与单位的配对、空白与重复段、术语及缩写。已在术语表登记的缩写可在仅出现该缩写的源段落中原样保留。

## 异常处理

| 情况 | 处置 |
|---|---|
| 无 PDF 引擎（无 PyMuPDF） | 用 harness `pdf-text-tool` 取文本，落成 `.txt`，再跑 `extract_source.py --input xx.txt` |
| 扫描件/无文字层 | 用 `ocr-tool` 识别；识别质量不足处 `status=uncertain`，写入 `not_reported` |
| 公式/表格是图片 | 保留图片引用并在 `note` 标注"图片，未文本化"；不编造公式内容 |
| 参考文献无法解析 | 逐条原文保留，`status=uncertain`，不猜测字段 |
| 原文残缺/语言混杂 | 按实际文字翻译，`note` 标注"原文残缺/混语"；缺失内容写 `not_reported` |
| 材料缺失 | `status=failed` + `status_reason`，不编造 |

## 约束

- 资源 ≤50 个 UTF-8 文本文件、单文件 ≤500KB、总量 ≤2MB、无符号链接；
- 预算每案例 64 次模型请求 / 900 秒 / 单次 16384 tokens（含推理）。确定性抽取与校验 0 次请求，模型只做"读题、译名决策、逐段翻译、修复、收口"；
- 不写死机器绝对路径、不调用特定模型接口、无模型专属命令（多 agent 兼容）；
- 不编造：读不出、不确定、原文缺失分别如实标注；示例输出必须标"示例"。
