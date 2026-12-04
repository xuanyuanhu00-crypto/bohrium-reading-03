# 最小调用示例（自包含合成数据，非正式案例结果）

本示例演示抽取、术语锁定、逐段翻译、校验、装配和契约检查的完整流程。`fixture/translated.json` 是明确标注的示例译文，因此复跑接口不需要模型请求；真实任务必须由模型根据当前原文重新翻译，不能直接套用该文件。

## 输入

`examples/fixture/` 包含：

- `paper.txt`：标题和一个含 `80.5%`、`500`、`3.7 V`、`[3]` 的合成段落；
- `terminology.json`：两个锁定译名；
- `translated.json`：与 `txt-1`、`txt-2` 对齐的示例译文；
- `case.json`：声明 `segments` 和 `terminology` 两个动态业务字段。

## 调用

从 Skill 根目录执行：

```bash
python scripts/extract_source.py \
  --input examples/fixture/paper.txt --out /tmp/reading03-demo/source.json

python scripts/verify_translation.py \
  --source /tmp/reading03-demo/source.json \
  --translated examples/fixture/translated.json \
  --terms examples/fixture/terminology.json \
  --out /tmp/reading03-demo/verification.json

python scripts/assemble_result.py \
  --case examples/fixture/case.json \
  --source /tmp/reading03-demo/source.json \
  --translated examples/fixture/translated.json \
  --terms examples/fixture/terminology.json \
  --verification /tmp/reading03-demo/verification.json \
  --out /tmp/reading03-demo/result.json \
  --bilingual-out /tmp/reading03-demo/bilingual.md

python scripts/case_contract.py \
  examples/fixture/case.json /tmp/reading03-demo/result.json
```

## 已执行的示意结果

开发期实际复跑得到：

- 2 个原文段、2 个译文段，段号一一对应；
- `completeness=1.0`、`failed_checks_total=0`；
- 2 条术语一致，4 个数字、2 个单位及 1 个引用标记保留；
- `result.json status=success`，同时生成可人工核查的 `bilingual.md`；
- `case_id` 和动态字段类型检查通过。

`result.json` 片段（示例）：

```json
{
  "case_id": "demo-001",
  "status": "success",
  "segments": [
    {"id": "txt-1", "kind": "body", "source_text": "Lithium-Ion Battery Degradation",
     "target_text": "锂离子电池退化", "status": "translated"},
    {"id": "txt-2", "kind": "body",
     "source_text": "The capacity retention was 80.5% after 500 cycles at 3.7 V [3].",
     "target_text": "在 3.7 V 下循环 500 次后，容量保持率为 80.5% [3]。",
     "terms_used": ["容量保持率"], "status": "translated"}
  ],
  "verification": {"completeness": 1.0, "terminology_inconsistent": 0,
                   "numbers_missing": 0, "units_missing": 0, "citations_missing": 0}
}
```

## 重复运行与故障排查

- 修改 `source.json`、`translated.json` 或 `terminology.json` 后必须重跑校验；输入哈希变化会使装配结果降为 `partial`，不能复用旧报告冒充当前结果。
- 校验报告含生成时间，因此重复运行应比较 `summary`、逐段检查和输入哈希，不要求整个 JSON 字节相同。
- 术语候选只是启发式建议。示例中的 `capacity retention` 由审阅者补充，真实任务也需先审阅再锁定。
- 空译、重复段、多余段、数字/单位缺失及有序对应错误不能用删除校验输入的方式消除。
