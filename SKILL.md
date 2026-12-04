---
name: literature-translator
description: >
  Translate a scientific paper (PDF or text) into a target language as
  paragraph-aligned bilingual output with locked terminology and traceable
  provenance. Use when a task requires translating a paper, an abstract, or a
  specified section while preserving terminology consistency, paragraph
  completeness, numbers/units/formulas/citations, condition-value mappings,
  and requiring every translated segment to point back to the source. Do not use for summarization,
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

> **路径约定**：下文 `scripts/...` 指本 Skill 安装目录下的脚本（评测环境通常为 `/skills/weekly-skill/scripts/...`）。请用该**绝对路径**调用（如 `python /skills/weekly-skill/scripts/extract_source.py ...`），不要依赖当前工作目录。各脚本保留独立 CLI；装配器会导入同包校验器，对当前输入现场复验。

1. **读题**：读 `/input/case.json` 与 `task.md`，取得 `case_id`、材料路径、目标语言（默认英→中）、以及 `task.md` 声明的 `output_contract` 字段名。
2. **抽取**（0 次模型请求）：
   ```bash
   python scripts/extract_source.py --input <material> --out /app/work/source.json
   ```
   得到：有序段落（`segments[]`，含 `page`/`pages`/`bbox`/`kind`）、章节树、术语候选、数字/单位、引用标记、公式标记、图/表题注清单。
   上页末尾无句读、下页首块小写开头的跨页段落会合并为一个段并记
   `pages: [上页, 下页]`（`status=reconstructed`，note 含 `cross-page`），
   引用其页码出处时用全部物理页；标题绝不吸收续段。不能确认的仍按页分开锚点。
3. **建术语表**：审阅 `terminology_candidates`，为每个（或高价值）术语给出**唯一锁定译名**，写入 `/app/work/terminology.json`：
   ```json
   {"terms": [{"source": "Lithium-ion battery", "target": "锂离子电池",
               "locked": true, "pos": "noun", "note": "全篇统一", "variants": ["Li-ion battery"]}]}
   ```
   锁定的译名在标题、摘要、正文、图注、结论中**必须一致**。同一概念的不同写法（全称/缩写）归并到同一条目，用 `variants` 记录。
4. **分段翻译**：长文先运行 `python scripts/plan_translation.py --source /app/work/source.json --terms /app/work/terminology.json --out-dir /app/work/batches`。
   从 `index.json` 读取本轮的批次。批次含相关锁定术语，批次开头还可能含已完成的相邻双语段末，供衔接参考。
   完成后按原 ID 更新 `translated.json`，先保存第一批可核结果。续跑传 `--translated` 和当前 `--terms`，
   译名与当前锁定术语不合的段落重新排入批次，由 `terminology_to_recheck` 指出需查的词。批次的 `source_sha256` 原样随该段写入译文账本。若同 ID 的原文后来变更，计划会重开该段，终检会报告 `source_binding`。
   中断后给计划命令加 `--translated /app/work/translated.json`，继续处理缺失或未确认段。超长单段允许分句起草，合回该段原 ID。每段必须：
   - 携带本节标题 + 上一段结尾作为上下文（解决跨段指代）；
   - 强制使用 `terminology.json` 的锁定译名；
   - **保留**段落边界与编号，不合并、不拆散、不遗漏、不重复；
   - **原样保留**数字、单位（拉丁字母）、公式（`$...$`/LaTeX）、引用标记（`[n]`/`(Author, Year)`）、图/表编号；
   - 准确处理：指代对象（代词必要时还原为具体名词）、否定与限定（not/only/unless/except/without → 不/仅/除非/除…外/没有，保持作用范围）、因果与让步（because/thus/however/although/whereas → 因为/因此/然而/尽管/而，保持方向）。
   - **逐项绑定对应关系**：`A and B ... x and y, respectively` 译为「A 和 B 分别为 x 和 y」时，必须按原顺序绑定 A→x、B→y；样品组、龄期/温度等条件、数值和对照对象不得因数字齐全而判为正确。表格保留行列结构，数值不得移到同一样品或条件的其他单元格。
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
   产出：完整性、术语一致性、数字/单位/引用/公式保留、否定标记、比较符方向（`>`/`<`/`≥`/`≤`/`≈` 可用同向符号或同向中文词，反向词或比较关系丢失均判失败），以及 `respectively` 有序数值配对和可解析管道表格的行列、完整数值—单位对应检查 + 人工复核清单。译文即使不写「分别」也会尝试按数量顺序核对。`correspondence_failed > 0` 进入 `failed_checks_total`；未定位对应译句或无法恢复配对的项目计入 `correspondence_unresolved`，保留具体复核项并使最终结果为 `partial`，不视为自动通过。
6. **修复**：对未通过的检查项，改 `translated.json`（术语不一致→改回锁定译名；数字/单位/引用缺失→补回；比较符方向翻转或丢失→恢复原文方向；`respectively` 错配→按原顺序恢复条件与数值配对；表格错配→按行列放回数值；段落缺失→补译），重跑步骤 5 直到关键项通过。不得通过删除校验输入或把失败项移到人工复核来消除错误。
7. **组装**：
   ```bash
   python scripts/assemble_result.py \
     --case /input/case.json --source /app/work/source.json \
     --translated /app/work/translated.json --terms /app/work/terminology.json \
     --verification /app/work/verification.json \
     --out /app/output/result.json --bilingual-out /app/output/bilingual.md
   ```
8. **收口**：装配时优先传 `--case /input/case.json`。装配器始终对当前 source/translated/terms 现场重跑校验，状态和 `result.verification` 只采用真实报告；外部 `verification.json` 的 `summary`、逐项 `pass` 或额外通过标记均不被信任。外部报告须含 `translation-verifier` 标识及三个正确 SHA-256，且除生成时间外与现场报告一致；缺哈希、哈希变化或报告不一致均至少为 `partial`，并在 `uncertainty`/`change_records` 留痕。空原文或未决对应同样不能为 `success`。`--out`、`--bilingual-out` 与所有输入必须是不同路径。案例字段名与默认字段不同或需要额外回答时，把对应业务值写到 JSON 对象，再以 `--fields` 重跑；不得用其覆盖 segments、terminology、sources、verification 等派生证据字段。两个输出先写临时文件再备份替换，普通第二输出失败会回滚；若进程在两次替换之间崩溃，重跑装配以恢复一致。运行 `python scripts/case_contract.py /input/case.json /app/output/result.json`。复查数值与单位的配对、空白与重复段、术语及缩写。已在术语表登记的缩写可在仅出现该缩写的源段落中原样保留。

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
