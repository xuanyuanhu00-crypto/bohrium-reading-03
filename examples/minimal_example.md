# 最小调用示例（示例数据，非正式案例结果）

> 本示例仅说明接口与完整流程；其中的源文、译文、术语均为**示例**，不冒充任何正式案例结果。

## 输入

- 源文 `paper.txt`（示例，合成）：

```
Lithium-Ion Battery Degradation

The capacity retention was 80.5% after 500 cycles at 3.7 V [3].
```

- `case_id`：`demo-001`（示例）

## 调用

```bash
python scripts/extract_source.py --input paper.txt --out /app/work/source.json
# → 模型据 terminology_candidates 锁定术语，写 /app/work/terminology.json
# → 模型逐段翻译，写 /app/work/translated.json
python scripts/verify_translation.py \
  --source /app/work/source.json --translated /app/work/translated.json \
  --terms /app/work/terminology.json --out /app/work/verification.json
python scripts/assemble_result.py \
  --case-id demo-001 --source /app/work/source.json \
  --translated /app/work/translated.json --terms /app/work/terminology.json \
  --verification /app/work/verification.json \
  --out /app/output/result.json --bilingual-out /app/output/bilingual.md
```

## 示意输出（示例）

`terminology.json`（示例）：

```json
{"terms": [{"source": "capacity retention", "target": "容量保持率",
            "locked": true, "pos": "noun", "note": "", "variants": []}]}
```

`result.json` 片段（示例）：

```json
{
  "case_id": "demo-001",
  "status": "success",
  "status_reason": "全部段落已翻译，确定性校验无未通过项",
  "segments": [
    {"id": "txt-1", "kind": "title", "source_text": "Lithium-Ion Battery Degradation",
     "target_text": "锂离子电池退化", "status": "translated"},
    {"id": "txt-2", "kind": "body",
     "source_text": "The capacity retention was 80.5% after 500 cycles at 3.7 V [3].",
     "target_text": "在 3.7 V 下循环 500 次后容量保持率为 80.5% [3]。",
     "terms_used": ["容量保持率"], "status": "translated"}
  ],
  "verification": {"completeness": 1.0, "terminology_inconsistent": 0,
                   "numbers_missing": 0, "units_missing": 0, "citations_missing": 0}
}
```

要点：译文逐段对齐原文段号，术语用锁定译名（容量保持率），数字/单位/引用（80.5%、3.7 V、[3]）原样保留，每条译文可经 `sources[]` 指回原文。
