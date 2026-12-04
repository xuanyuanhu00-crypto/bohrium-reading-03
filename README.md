# 文献翻译 Skill（literature-translator）

把一篇（或一个明确段落区间的）真实科研文献翻译成**段落级双语对照**结果，术语全篇锁定、数字/单位/公式/引用可核验、每条译文可指回原文。面向"术语稳、段落全、关系准、可核验"四个文献翻译高频难点。

## 设计原则

- **确定性脚本做结构，模型只做翻译与译名决策。** 抽取、分段、术语候选、数字/单位/引用清单、完整性/一致性校验全部由 Python 确定性完成（0 次模型请求）；模型只做读题、术语译名决策、逐段翻译、按校验修复、收口。
- **多 agent 兼容。** 智能在脚本里，不在某个 agent 的提示词格式里；SKILL.md 只写接口与契约，任何 agent 都能跑同一套脚本得到字节级一致的结构结果。
- **诚实标注。** 读不出、不确定、原文缺失分别如实标 `uncertain`/`untranslated`/`not_reported`，绝不猜补。

## 文件结构

```
SKILL.md                        # 薄接口：触发条件/输入输出/工作流/异常处理
README.md                       # 本说明
GITHUB_URL.txt                  # 作品 GitHub 公开链接（第一行）
scripts/
  extract_source.py             # PDF/文本 → source.json（段落+术语候选+数字/单位/引用/公式/题注清单）
  verify_translation.py         # source+translated+terms → verification.json（确定性校验+人工复核清单）
  assemble_result.py            # 现场复验并合并 → result.json（契约）+ bilingual.md（安全双输出）
resources/
  result.schema.json            # result.json 契约（draft-07）
  terminology.schema.json       # 锁定术语表格式（draft-07）
  translation_brief.md          # 翻译体例约定（术语/数字单位/否定限定/因果让步/公式引用/段落）
examples/
  minimal_example.md            # 最小调用示例（含标注为"示例"的输出）
tests/
  test_semantic_correspondence.py  # respectively 有序映射与管道表格对应回归测试
```

## 依赖与安装

- Python 3.9+；标准库即可运行 `verify_translation.py` / `assemble_result.py` 与文本路径的 `extract_source.py`。
- PDF 输入需 `PyMuPDF`（`pip install pymupdf`）。无 PDF 引擎时，按 SKILL.md 降级：用 harness `pdf-text-tool` 取文本落成 `.txt` 再走文本路径。
- 运行环境工具：`pdf-text-tool`、`pdf-render-tool`、`ocr-tool`、`office-renderer`、`latex-compiler`（评测沙箱提供）。

## 使用流程

```bash
# 1. 抽取（0 次模型请求）
python scripts/extract_source.py --input <material> --out /app/work/source.json

# 2. 模型审阅 terminology_candidates，锁定译名 → terminology.json（格式见 resources/terminology.schema.json）

# 3. 模型逐段翻译（携带节标题+上文，强制锁定译名） → translated.json

# 4. 校验（0 次模型请求）
python scripts/verify_translation.py \
  --source /app/work/source.json --translated /app/work/translated.json \
  --terms /app/work/terminology.json --out /app/work/verification.json

# 5. 模型按未通过项修复 translated.json，重跑 4 至关键项通过

# 6. 组装契约 + 双语对照（装配器会对当前三份输入现场复验）
#    --verification 保持 CLI 兼容，但外部 summary/pass 不参与成功判定；不一致时至少 partial
python scripts/assemble_result.py \
  --case /input/case.json --source /app/work/source.json \
  --translated /app/work/translated.json --terms /app/work/terminology.json \
  --verification /app/work/verification.json \
  --out /app/output/result.json --bilingual-out /app/output/bilingual.md

# 7. 动态业务字段可用 --fields /app/work/case-fields.json 补齐后重跑，再核查契约
python scripts/case_contract.py /input/case.json /app/output/result.json
```

## 输入要求

- `/input/case.json`：含 `case_id` 与材料路径；`/input/task.md`：含目标语言与 `output_contract` 字段名。
- 材料：论文 PDF（优先）或 `.txt`/`.md` 文本。**读实际文件内容**，不凭标签猜测。

## 术语表格式

见 `resources/terminology.schema.json`。每个条目：`source`（原文术语）、`target`（唯一锁定译名）、`locked: true`、`pos`、`note`、`variants`（同一概念的全称/缩写/同义写法）。锁定译名在标题、摘要、正文、图注、结论中必须一致。

## 段号与对齐约定

- 段号 `seg-N`（PDF）或 `txt-N`（文本）由 `extract_source.py` 统一分配，全文唯一、与原文一一对应。
- `translated.json` 的每段以相同 `id` 对齐原文；译文缺段 = 完整性校验失败。
- 每段带 `page`/`bbox`/`section_id`，`sources[]` 记录"译文 → 原文页码+段号+逐字摘录"，可逐条回查。

## 未译标注规则

- 读不出/原文残缺/图片型公式表格：该段 `status=untranslated` 或 `uncertain`，`note` 写明，列入 `not_reported`。
- 校验未通过且无法自动修复：列入 `verification.human_review` 与 `result.uncertainty`，由人工确认。

## 限制（诚实声明）

校验器按段落逐次核对数值、单位、引用和常见数值与单位配对，并报告空白、重复及多余译段。装配器始终针对当前 source/translated/terms 调用同一校验函数现场重跑，`result.verification` 与状态来自真实报告；`--verification` 仅用于外部报告一致性审计。外部报告缺少有效哈希、绑定旧输入，或任一实质内容与现场报告不同，均至少判为 `partial` 并记录；即使伪造报告带有正确 SHA-256，也不能用虚假 `summary`/`pass` 获得 `success`。输入改动后应重跑 `verify_translation.py` 刷新外部报告，再用 `assemble_result.py --case <case.json>` 和 `case_contract.py` 核对当前交付物。涉及数值与具体样品、表格行或比较对象的语义绑定时，回查段落和原表。

开发期对照中，原版校验器漏过了互换数值单位、`25` 改成 `125`、重复段和空译段。新版在同一组输入中定位了四类问题。另用公开铜渣水泥论文的结果节节选完成双语核验。整篇长文的译文质量仍需按实际案例复查。

- 术语候选为启发式抽取（缩写/首字母大写短语/领域词缀），可能漏词或误收，**须由模型审阅后锁定**；复数/变体依靠 `variants` 归并。
- 否定/限定为计数级启发式，指代对象、否定语义范围、因果与让步的语义忠实度**需人工复核**（已列入 `not_auto_checkable`）。
- 公式按标记保留，不做 LaTeX 全保真；扫描件需 OCR，质量不足处如实标注。

## 维护

- 版本：脚本内 `VERSION`；改动需同步更新 README 与示例。
- 复用：`result.schema.json` / `terminology.schema.json` / `translation_brief.md` 可直接迁移到其它学科文献翻译。
- 自测：`PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests`（合成样例，含正/反两例）。

## 可靠性、维护与复用

- **独立验收**：[最小示例](examples/minimal_example.md) 附带原文、锁定术语、示例译文和动态 case，可离线跑通抽取、校验、双语装配及契约检查。`python examples/self_check.py` 进一步一键执行 13 项自检步骤；其中 12 项 unittest 覆盖 BOM/过期报告、正确哈希伪造报告及第二输出发布失败回滚，生成 [自检报告](examples/self-check-report.json)。
- **重复运行**：校验以 source/translated/terms 的 SHA-256 绑定当前输入，装配时无视外部摘要并现场复验。外部报告与现场报告比较时仅忽略 `meta.generated_at`；缺少 verifier、任一哈希或实质报告内容不一致都记入 `uncertainty`，且不能为 `success`。中间 JSON 同时接受无 BOM 与 UTF-8 BOM，兼容常见 Windows 编辑器输出。空原文、真实摘要字段缺失或未决对应关系均不得判为 `success`。
- **异常恢复**：空译、重复段、术语或对应关系失败时先保存 `partial`，按 verification 修复；缺 PDF 引擎或扫描件按 SKILL.md 的文本/OCR 降级路径处理。`result.json` 与 `bilingual.md` 先分别写入目标目录临时文件并刷新，再备份旧输出、逐个原子替换；第二次写入或替换失败会清理暂存并回滚已替换输出，不留下新的 `success result`。进程在两次替换之间被强杀仍可能留下混合版本，需重跑装配恢复一致。
- **维护约束**：校验规则、Schema、翻译体例和示例须同步修改；示例译文只能标为合成接口数据，真实任务不得套用。脚本版本见各自 `VERSION`，当前语义校验器为 1.2.0、装配器为 1.1.0。
- **复用边界**：术语候选和否定检查是启发式，机检通过不证明全部语义忠实；长文质量仍需按章节和图表抽查。

## 创新证据（开发期消融）

运行 `python examples/ablation.py` 可复现 [消融报告](examples/ablation-report.json)。基线只检查段号和数字集合，在龄期互换、表格单元格互换、数值—单位互换三类错误上均为零检出；当前对应关系校验检出 3/3，且正确 respectively、表格、单位及非数值条件重排共 4/4 通过。该结果证明新增有序对应和单位配对相对简化结构校验的价值，不是基础 Agent 对照，也不覆盖指代和全部语义。
