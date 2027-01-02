# V1.2 Provider 对比报告（OCR_Test_Set_V1 真实四模式基准）

- 数据来源：`benchmark-results/ocr-test-set-v1-v12/`（`report.json` / `provider-comparison.json` / `sample-results/`），全部为真实 Provider 调用结果，无 Mock、无回放。
- 运行脚本：`pdf-engine-benchmark --v12 --resume --result-dir benchmark-results/ocr-test-set-v1-v12 benchmarks/ocr-test-set-v1.manifest.json`；随后用修复后的代码（见 `06_TEST_REPORT.md` §5）对 3 个受已知缺陷影响的样本/模式做真实重跑，并重评全部存储文档（重跑记录见目录内 `finalize-log.json`）。
- 数据集：`OCR_Test_Set_V1`，10 个样本 / 31 页；Ground Truth 来自数据集官方标注（`source_verified` / `partial`），**不是**人工二次逐字核验，更不是任何 OCR 引擎输出。
- 评测规则：同一输入、同一套预热/输出/评分流程，四种模式只在路由计划上不同（见 `05_BENCHMARK.md`）。

## 1. 引擎运行结果（10 样本 / 31 页）

| 模式 | completed | partial | failed | 文本 CER | 文本完整率 | WER | 数值字段准确率 | 需人工复核页 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `native_only` | 1 | 9 | 0 | 0.6855 | 0.4945 | 0.7706 | 0.5849 | 31 |
| `paddle_only` | 9 | 1 | 0 | 0.7053 | 0.5349 | 0.8689 | 0.7807 | 20 |
| `mineru_only` | 9 | 0 | 1 | **0.3451** | **0.6958** | **0.4282** | 0.3003 | 22 |
| `smart_routing`（参照） | 10 | 0 | 0 | 0.6391 | 0.6615 | 0.7449 | 0.4073 | 21 |

说明：
- `native_only` 除纯文本 PDF 外均为 `partial`（无文字层或仅有部分文字层，未调用任何 Provider，这是预期行为）。
- `paddle_only` 唯一的 `partial` 为 OCR-002 第 6 页：重试队列满后遇到 `submission_ambiguous`（提交结果不确定时主动停止自动重提，避免重复计费任务），该页保留失败状态与 transport 失败计数。
- `mineru_only` 唯一的 `failed` 为 OCR-009（旋转排版）：MinerU 返回了 665 KB 原始 zip（已归档），但适配器解析出 0 个内容 Region，按 `invalid_result` 记为失败并保留原始证据；该样本此模式无有效输出参与文本 CER 计算。

数值字段准确率的分项（GT 文本中抽取日期/金额/编号 token）：

| 模式 | 日期 | 金额 | 编号 | 数值字段（合计） |
| --- | --- | --- | --- | --- |
| `native_only` | 0.25 | 0.00 | 0.5979 | 0.5849 |
| `paddle_only` | 0.50 | 0.00 | **0.7962** | **0.7807** |
| `mineru_only` | 0.25 | 0.00 | 0.3056 | 0.3003 |
| `smart_routing` | 0.50 | 0.00 | 0.4129 | 0.4073 |

金额 token 在 GT 中仅 6 个（全部为 ¥/元 等写法），所有模式的金额准确率均为 0；该分项样本量过小，不足以得出金额识别结论。

## 2. 能力对比（三单引擎，按 GT 可用页池化）

| 能力 / 指标 | `native_only` | `paddle_only` | `mineru_only` | 更优者 |
| --- | --- | --- | --- | --- |
| 文本 CER（越低越好） | 0.6855 | 0.7053 | **0.3451** | mineru_only |
| 文本完整率 | 0.4945 | 0.5349 | **0.6958** | mineru_only |
| 表格行/列数准确率（3 张表 / 2 样本） | 0.0000 / 0.0000 | 0.0000 / 0.0000 | **1.0000 / 1.0000** | mineru_only |
| 表格单元格识别准确率 | 0.0000 | 0.0000 | **0.5351** | mineru_only |
| 表格单元格位置匹配率 | 0.0000 | 0.0000 | **0.5088** | mineru_only |
| 表格结构完整率 | 0.0000 | 0.0000 | 0.3333 | mineru_only（低） |
| 公式精确匹配率（17 条带 LaTeX 的 GT 公式） | 0.0000 | 0.0000 | 0.0000 | 并列 0 |
| 公式结构错误率 | 0.0000 | 0.0000 | 0.0000 | 无匹配预测 |
| 阅读顺序 pairwise（最高者） | 0.7634 | 0.6876 | **1.0000** | mineru_only |
| 阅读顺序标准相邻对保持率 | 0.8620 | 0.7760 | **1.0000** | mineru_only |
| BBox 平均 IoU（IoU≥0.5 已匹配框） | **0.9933** | 0.6817 | 0.8395 | native_only |
| BBox F1（召回受 GT 区域数量影响） | **0.3324** | 0.2357 | 0.2343 | native_only |
| BBox precision / recall | 0.7418 / 0.2142 | 0.1862 / 0.3209 | 0.6156 / 0.1447 | — |
| 坐标越界率（越界框/检查框） | 0.0000 | 0.0000 | 0.0000 | 全部为 0 |

关键限制（必须与数字一起读）：
- **GT 覆盖**：OCR-001（中文扫描件）无任何人工可核验参考答案，全部指标 `not_available`；OCR-003 文本参考为 `null`（仅坐标可算）；OCR-004 第 1 页 86 条公式无 LaTeX、仅第 2 页 5 条有 LaTeX；OCR-009 仅 12/24 条公式有 LaTeX；OCR-010 第 2 页标注 `unavailable`。
- **表格**：只有 OCR-005、OCR-008 共 3 张表有 HTML 参考（OCR-003 的表格有 bbox 但无 HTML，不评分）；`paddle_only` 强制模式只跑 `paddle_text_ocr` 任务，不返回表格结构，所以表格指标为 0 不能推广为"PaddleOCR 不支持表格"。
- **公式**：所有模式 `formulas_matched = 0`（预测公式块与 GT 公式框 IoU≥0.5 匹配数为 0，且预测公式块没有 LaTeX payload）。因此 0% 精确匹配率只能说明"本次运行未产出可与 GT 对齐的 LaTeX 公式"，不能说明各引擎的公式识别能力孰高孰低。公式维度属于**需要人工/专项补测**的能力。
- **阅读顺序**：各模式实际可测样本数不同（native 2、paddle 6、mineru 5、smart 6），因为只有与 GT 框 IoU≥0.5 匹配上的块才进入顺序比较；mineru_only 的 1.0000 来自 5 个样本 1235 对，不代表全集。
- **坐标**：F1 的分母含 GT 中所有 text/table/formula 区域（1583），而各引擎只输出其定义下的 block（native 457、paddle 2728、mineru 372），粒度不一致；平均 IoU 高只说明已匹配框贴合好，不代表召回高。

## 3. 对应 7 个问题的回答（q1–q4，详见 `report.json.answers`）

| 问题 | 答案（仅基于本次实测） | 关键数值 |
| --- | --- | --- |
| q1 最佳文本引擎 | `mineru_only` | CER 0.3451（native 0.6855、paddle 0.7053） |
| q2 最佳表格引擎 | `mineru_only` | 单元格准确率 0.5351（native/paddle 0.0） |
| q3 最佳公式引擎 | 无法判定（三者均为 0，无匹配预测） | exact_match_rate 全 0；见上方限制 |
| q4 最佳阅读顺序引擎 | `mineru_only` | pairwise 1.0000（样本覆盖 5 个） |

## 4. 结论与边界

1. 在 `OCR_Test_Set_V1` 的 GT 可测范围内，**MinerU VLM 是文本、表格、阅读顺序三项的最佳单引擎**；PaddleOCR 在数值字段（尤其编号）上更高（0.7807 vs 0.3003），native 的 BBox 贴合度最高。
2. 该数据集只有 10 个样本、31 页，且 GT 为官方标注而非人工复核，公式与表格的样本量极小；**本报告不构成"某引擎普遍更优"的验收结论**，只作为当前基线，正式准入线需在更大开发集上标定。
3. `api_cost` 与 `cost_known`：PaddleOCR AI Studio 与 MinerU 响应均未返回金额字段，报告如实输出 `api_cost: null`、`cost_known: false`；未用估算值填充（见 `09_PERFORMANCE_AND_COST_REPORT.md`）。
4. 复现命令与产物见 `05_BENCHMARK.md` 与 `06_TEST_REPORT.md`；逐样本明细在 `benchmark-results/ocr-test-set-v1-v12/sample-results/<sample>/<mode>.json`。
