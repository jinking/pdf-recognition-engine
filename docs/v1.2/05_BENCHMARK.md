# PDF Recognition Engine V1.2 — Benchmark 升级说明

- 代码位置：
  - `src/pdf_recognition_engine/benchmark_gt.py`：Ground Truth 归一化读取（只读、不补造）
  - `src/pdf_recognition_engine/benchmark_metrics.py`：指标原语（文本 / 数字 / 表格 / 公式 / 阅读顺序 / 坐标）
  - `src/pdf_recognition_engine/benchmark_v12_scoring.py`：单文档评分（按 GT 可用页逐页计算并聚合，不可用则返回 `not_available`）
  - `src/pdf_recognition_engine/benchmark_v12.py`：四模式 runner、跨样本聚合、三份报告 + Markdown
  - `src/pdf_recognition_engine/benchmark.py`：CLI 增加 `--v12` / `--modes`（默认四模式）/ `--resume`；未加 `--v12` 时保持 V1.1 `run_manifest` 行为不变
- 真实四模式运行结果（2027-01-02，`OCR_Test_Set_V1`）已保存在 `benchmark-results/ocr-test-set-v1-v12/`，解读见 `07_PROVIDER_COMPARISON_REPORT.md`、`08_SMART_ROUTING_EVALUATION_REPORT.md`、`09_PERFORMANCE_AND_COST_REPORT.md`
- 基准 manifest：`benchmarks/ocr-test-set-v1.manifest.json`（指向解压/构建后的 `OCR_Test_Set_V1/`，数据集本身不入库）
- 产物目录约定：`benchmark-results/<run-name>/{report.json, report.md, provider-comparison.json, routing-analysis.json, sample-results/<sample_id>/<mode>.json}`（`runs/<mode>/<document_id>/` 为逐文档原始输出，含 Provider 证据，默认被 `.gitignore` 忽略）

## 1. 四种模式（同一输入、统一评测规则）

| 模式 | `run_document(route_override=...)` | 行为 |
|---|---|---|
| `native_only` | `"native_pdf"` | 仅本地 PyMuPDF 原生提取；无 fallback、不合并、不调用 Provider |
| `paddle_only` | `"paddle_text_ocr"` | 仅 PaddleOCR text 任务（`PP-OCRv6`）；无 fallback |
| `mineru_only` | `"mineru_vlm"` | 仅 MinerU VLM（`MINERU_MODE=vlm`）；无 fallback |
| `smart_routing` | `None` | V1.2 默认：能力路由 + 质量评估 + 有界升级（最多 2 次 Provider 调用 / 页） |

强制模式使用 `build_forced_route_plan()`：`max_attempts=1`、`fallbacks=()`、`allow_native_text_merge=false`，页面的 `route_decision.reason` 为 `Benchmark forced single-engine mode: <route>`。四种模式对同一 PDF 都执行相同的 ingest/preflight/输出 Schema 校验/资产一致性校验，区别仅在路由计划。

`run_benchmark()` 对每个样本每个模式调用 `run_document()`，再调用 `score_sample(document, ground_truth, duration_seconds=<wall time>, pages_attempted=<page_count>)`。失败的样本/模式不会从报告中删除：记录 `error_type` 与 `unavailable` 评分原因。

## 2. Ground Truth 约定（OCR_Test_Set_V1）

- Ground Truth 只来自数据集官方标注或 PDF 自身文字层，**不使用任何 OCR 引擎输出作为参考**。
- `benchmark_gt.load_sample_ground_truth()` 兼容 OCR_Test_Set_V1 的三种 `text.json` 结构：页面列表、带 `page_number` 的单页对象、无 `page_number` 的 OmniDocBench 单页对象（按第 1 页处理）。
- 每页可独立标记 `unavailable`（如 OCR-010 第 2 页），不可用页不评分；样本级 `unavailable`（OCR-001）整份不评分。
- 缺失字段不补造：例如 OCR-003 的表格只有 bbox 无 HTML → 表格指标 `not_available`，但坐标/性能指标仍可计算。

OCR_Test_Set_V1（10 样本 / 31 页）本仓库环境可用的标注覆盖（由 `load_sample_ground_truth` 读取 `annotation_status.json` 与 `text.json` 得出）：

| 样本 | 状态 | 可用页/总页 | 文本参考 | 表格参考（HTML） | 公式参考（LaTeX） | 阅读顺序参考 |
|---|---|---|---|---|---|---|
| OCR-001 中文扫描件 | unavailable | 0/6 | — | — | — | — |
| OCR-002 原生文本 | source_verified | 12/12 | ✓ | — | — | ✓ |
| OCR-003 复杂表格 | partial | 1/1 | —（文本为 null） | ✓（无 HTML） | — | — |
| OCR-004 数学公式 | partial | 2/2 | 部分页 | — | ✓（第 1 页 86 条无 LaTeX，第 2 页 5 条有 LaTeX） | ✓ |
| OCR-005 双栏学术论文 | source_verified | 1/1 | ✓ | ✓ | — | ✓ |
| OCR-006 模糊中文教材 | source_verified | 1/1 | ✓ | — | — | ✓ |
| OCR-007 中文表单 | source_verified | 2/2 | ✓ | — | — | — |
| OCR-008 手写混合文档 | source_verified | 2/2 | ✓ | ✓ | — | ✓ |
| OCR-009 旋转排版文档 | partial | 1/1 | ✓ | — | ✓（24 条） | ✓ |
| OCR-010 混合页面 | partial | 2/3（第 2 页 unavailable） | ✓ | — | — | ✓ |

说明：`annotation_status.json` 中的 `source_verified` 表示来自官方标注而非人工重新逐字核验；`partial` 表示仅部分字段可用。模型/引擎在这些参考上的数值只代表"与官方标注的一致程度"，不是人工金标准确率。

## 3. 指标定义（独立展示，不合并为单一分数）

所有文本比较先做 Unicode NFC 归一化（`normalize_text`：NFC + 空白折叠）。所有指标按页面计算后按样本聚合，报告中每组指标带 `status: measured | not_available`、`samples_measured` 与 `unavailable_reason`。

| 组 | 指标 | 计算口径 |
|---|---|---|
| text | `cer`, `character_errors`, `reference_characters`, `text_completeness`, `wer`, `word_errors`, `reference_words` | 参考文本 = GT 非 ignore 文本块按 reading_order 拼接；预测文本 = 非 table/formula/figure 的文本块按 reading_order 拼接。CER = Levenshtein(预测, 参考) / max(参考字符数, 1)；文本完整率 = `SequenceMatcher` 匹配上的参考字符数 / 参考字符数；WER = 词级编辑距离 / max(参考词数, 1) |
| numeric | `numeric_field_accuracy`, `date_accuracy`, `amount_accuracy`, `identifier_accuracy`, `*_precision`, `counts` | 在参考文本与预测文本中用正则提取日期（`YYYY-MM-DD` / `YYYY年M月D日` 等）、金额（`¥/￥/$/元/万/亿` 等）、编号（字母数字混合编号）token，用多重集合匹配；`counts` 记录 gt_tokens / pred_tokens / matched_gt / matched_pred |
| table | `row_count_accuracy`, `column_count_accuracy`, `cell_recognition_accuracy`, `cell_position_match_rate`, `structure_complete_rate`, `tables_without_structure` | 参考 HTML 表格展开 rowspan/colspan 成网格；预测表格取 bbox IoU 最大的 table block（无 bbox 按顺序），展开 `table.cells` 为网格；行列数正确率、单元格文本识别准确率（归一化文本）、位置匹配率、结构完整（行列与每格文本全部匹配）。无 HTML 的参考表计入 `tables_without_structure` 不评分 |
| formula | `exact_match_rate`, `formula_structure_error_rate`, `formulas_matched`, `formulas_exact`, `formulas_structure_error`, `formulas_without_latex` | 参考公式（优先 `equation_isolated` / 带 latex 的项）与预测 formula block 按 bbox IoU ≥ 0.5 一对一匹配（无 bbox 时按顺序）；`normalize_latex`（去 `$`、空白折叠）后相等为 exact，否则计结构/文本错误；参考 latex 缺失的条目只计入 `formulas_without_latex`，不伪造分母 |
| reading_order | `pairwise_order_accuracy`, `adjacent_order_accuracy`, `pairs_expected`, `pairs_concordant`, `adjacent_expected`, `adjacent_preserved` | 参考文本块与预测块按 bbox IoU ≥ 0.5 匹配；对匹配集合比较阅读顺序：所有对的一致率（pairwise）与相邻对保持率（标准阅读顺序匹配） |
| coordinate | `bbox_precision`, `bbox_recall`, `bbox_f1`, `bbox_mean_iou`, `out_of_bounds_rate`, `expected_regions`, `predicted_blocks`, `matched_regions` | 参考框（text_blocks + tables + formulas，取 `bbox_pt`）与预测块统一坐标框做类型无关贪心一对一 IoU ≥ 0.5 匹配；越界率 = 越界预测框数 / 检查框数 |
| performance | `document_seconds`, `page_seconds`, `provider_calls`, `escalation_count`, `api_cost`, `cost_known`, `unknown_cost_attempts`, `cache_hits`, `cache_hit_rate` | 处理耗时取 `run_document` 实际 wall-clock（含结构化耗时与文档内 Provider 调用）；`provider_calls` = `processing_attempts` 中非本地（非 pymupdf/pdfplumber）的调用数；`escalation_count` = `routing_trace.escalations` 总数；`api_cost` 仅对 Provider 返回了 `cost` 的调用求和，若存在未报告成本的调用则 `cost_known=false`、`api_cost=null`；`cache_hits` = `route_decision.reason` 含 `Reused completed page` 的页面数 |

未实现/不适用的指标不会被隐藏：缺失的参考数据只产生 `not_available` 与原因说明。

## 4. 报告产物

| 文件 | 内容 |
|---|---|
| `report.json` | `benchmark_version=1.2.0`、`manifest`、`ground_truth_provenance`、`mode_summaries`（每模式指标 + 样本计数 + 引擎结果计数 + 需人工复核页数）、`answers`（q1–q8）、`samples`（每样本每模式摘要）、`provider_comparison`、`routing_analysis` |
| `report.md` | 渲染版报告：四模式指标矩阵、四能力最佳引擎、smart routing vs best single engine、成本与耗时 JSON、需人工复核页面、Ground Truth 限制、方法学说明、不将 confidence 当准确率的声明 |
| `provider-comparison.json` | 三个单引擎模式在 text / table / formula / reading_order / coordinate / performance 各能力上的并排比较与 `best_mode`（仅基于可计算指标的实测值） |
| `routing-analysis.json` | smart_routing 概览（样本数、路由分布、升级次数、失败类型计数、指标）、各单引擎指标、`smart_routing_vs_best_single_engine`（各能力优势值）、成本耗时对比、`pages_needing_review` 列表 |
| `sample-results/<sample_id>/<mode>.json` | 单样本单模式的引擎摘要与完整评分（含 `page_results`、`reference_flags`、`scoring_status`） |

`answers` 回答的 7 个问题（外加 GT 限制说明 q8）：

- `q1_best_text_engine`：text CER 最低的单引擎模式（无可用数据时为 `null` 并解释）。
- `q2_best_table_engine`：table `cell_recognition_accuracy` 最高者。
- `q3_best_formula_engine`：formula `exact_match_rate` 最高者。
- `q4_best_reading_order_engine`：reading_order `pairwise_order_accuracy` 最高者。
- `q5_smart_routing_vs_single_engine`：对 text/table/formula/reading_order/coordinate 分别比较 smart_routing 与最佳单引擎，给出 `smart_routing_advantage` 与 `improved_over_best_single_engine`（任一值不可用时为 `null`）。
- `q6_cost_savings`：smart_routing 与单引擎的 page_seconds、provider_calls、api_cost、cost_known、escalation_count 对比。
- `q7_pages_needing_human_review`：所有需复核页面清单（样本、模式、页码、路由、质量状态、推荐动作、硬失败、警告）。
- `q8_ground_truth_limitations`：非 `scored` 的样本/模式及其 `scoring_status` / `unavailable_reason`，明确说明哪些指标无法计算。

## 5. 运行方式

```bash
# 准备数据（不入库）：将 OCR_Test_Set_V1 放到仓库根的上一级或仓库根目录
#   仓库根/benchmark 约定：OCR_Test_Set_V1/samples/*.pdf 与 OCR_Test_Set_V1/ground_truth/01..10
# 启动四模式基准（真实 Provider，需要 .env 中的 PaddleOCR / MinerU 凭证）
pdf-engine-benchmark --v12 \
  --result-dir benchmark-results/ocr-test-set-v1-v12 \
  benchmarks/ocr-test-set-v1.manifest.json

# 只跑部分模式（例如仅离线 Native Only）
pdf-engine-benchmark --v12 --modes native_only \
  --result-dir /tmp/native-only benchmarks/ocr-test-set-v1.manifest.json
```

测试（`tests/unit/test_v12_benchmark.py`，10 个用例）使用合成 PDF 与内存 Fake Provider，不依赖真实凭证、不依赖 OCR_Test_Set_V1，CI 可离线运行。

## 6. 与旧 Benchmark（`run_manifest`）的关系

- 旧 CLI（不加 `--v12`）继续走 `run_manifest()`，行为不变；V1.2 的评分模块独立命名为 `benchmark_v12_scoring.py`，避免与主工作区未提交的 V1.1 本地评分文件同名。
- V1.2 新增独立模块（`benchmark_gt/metrics/scoring/v12`），旧 `benchmark.py` 仅追加可选分支；旧 `tests/unit/test_benchmark*.py` 全部保持通过。
- 旧基准把 OCR 输出当作参考文本（V1.1 的 `baseline` 模式），V1.2 明确禁止：无人工/官方 Ground Truth 的样本一律 `not_available`，不计算准确率，不声称提升。
