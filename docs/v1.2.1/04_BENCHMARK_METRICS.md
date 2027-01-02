# V1.2.1 Benchmark 指标整改

状态：已实现并有测试覆盖（`tests/unit/test_v12_benchmark.py` 新增 6 个用例）。
`BENCHMARK_VERSION = "1.2.1"`。涉及 `benchmark_metrics.py`、`benchmark_v12_scoring.py`、
`benchmark_v12.py`、`benchmark_gt.py`。

## 1. 数值指标（§5.1）

`numeric_metrics()`（token 级 Counter 一对一交集匹配）现输出完整混淆统计：

- 顶层：`true_positive` / `false_negative` / `false_positive`、`numeric_recall`、
  `numeric_precision`、`numeric_f1`。
- 旧键 `numeric_field_accuracy` 保留并注明为 recall 别名（V1.2 报告兼容）。
- 日期/金额/编号分别给出 `{category}_recall`（旧 `{category}_accuracy` 别名保留）、
  `{category}_precision`、`{category}_f1`。
- `counts.<category>` 保留 `gt_tokens/pred_tokens/matched_gt/matched_pred` 原始数量，可追溯。
- 模式级汇总同样池化输出 P/R/F1 与 TP/FP/FN。

回归：`test_numeric_metrics_report_precision_recall_f1_and_error_counts`。

## 2. 公式指标（§5.2）

`_score_formulas` 重写：

- `formulas_expected`（非 ignore GT 公式）、`formulas_without_latex`（无 LaTeX 的 GT，
  只计数、不参与精确匹配）、`formulas_with_latex`。
- 带 LaTeX 的 GT 公式经 IoU≥0.5（无 bbox 的按序消费未用预测）匹配到预测公式块；
  **未匹配的 GT 公式计入 `formulas_missing`（算错误）**，不再被跳过。
- `formulas_exact` / `formulas_incorrect`（原 structure_error 更名）/ `formulas_extra`
  （未匹配任何 GT 的预测公式）。
- 汇比率：`exact_match_rate = exact / with_latex`、`recall = matched / with_latex`、
  `precision = exact / matched`（无匹配时为 `None`，不伪造 0）。
- 可用性：有公式但全无 LaTeX → `status="partial"`（比率的
  `unavailable_reason="Ground truth formulas have no LaTeX reference"`）；
  无公式 → `not_available`；`exact_match_rate` 全 0 的并列不再被选为"最佳引擎"
  （见 §5）。

回归：`test_formula_missing_and_extra_formulas_are_counted_as_errors`。

## 3. 表格指标（§5.3）

`_score_tables` 重写为一对一匹配：

- 有 bbox 的 GT 表格用 `greedy_iou_matches`（每个 GT 表、每个预测表最多被配一次）；
  无 bbox 的 GT 表格按文档顺序消费剩余未用预测；预测表**永不复用**。
- 新增 `tables_matched` 与 `table_match_rate = matched / scored`；
  保留六项要求指标：表格匹配率、行数准确率、列数准确率、单元格识别率、
  单元格位置匹配率、表格结构完整率。
- GT 表无 HTML 的部分计入 `tables_without_structure`，样本级与模式级状态降为
  `partial`（明确"比率只覆盖带结构参考的子集"）。

回归：`test_table_matching_is_one_to_one_between_gt_and_predictions`。

## 4. 阅读顺序指标（§5.4）

`_score_reading_order` 现在始终记录覆盖面：

- `gt_regions_total` / `predicted_regions_total` / `matched_regions`。
- `region_match_recall = matched / gt_total`、`region_match_precision = matched / pred_total`。
- `pairwise_order_accuracy` 与 `adjacent_order_accuracy`（后者为原
  `standard_reading_order_match_rate` 的别名）。
- GT 区域存在但一个都没匹配上：状态 `not_available` 且覆盖 recall 诚实置 0，
  不给出虚假的顺序得分。

回归：`test_reading_order_reports_match_coverage_not_only_matched_pairs`。

## 5. 指标可用性（§5.5）

- 每个维度状态明确三值：`measured` / `partial` / `not_available`。
- 每组指标新增 `gt_source`（来自 `annotation_status.json.ground_truth_source`）与
  `method`（计算方法说明；`METRIC_METHOD_NOTES`）。
- `_best_mode` 并列保护：所有值相等（含全 0）时 `best_mode=null`、`tie=true`，
  不再从全零结果里"选出最佳引擎"。
  回归：`test_provider_comparison_does_not_pick_a_best_engine_on_all_zero_ties`。
- 模式级 `_measured_entries` 同时池化 `measured` 与 `partial` 样本，
  汇总状态如实反映 partial 覆盖。
- 每个样本 `score_sample` 输出仍带 `reference_flags` 与
  `ground_truth_status/coverage/unavailable_reason`，缺 GT 不算准确率。

## 6. 对真实数据的影响（详见 07 文档）

对 V1.2 已归档四模式运行的离线重评显示：池化头部指标数值与 V1.2 一致（同一批引擎输出、
同一匹配算法），变化在于**新增诊断维度**：公式缺失 17 条被显式计入错误、
阅读顺序覆盖 recall（native 0.60 / paddle 0.31 / mineru 0.31 / smart 0.44）暴露
"pairwise 1.0 只是在 31% 覆盖的子集上取得"、公式 `best_mode` 由伪造的
`native_only` 改为并列 `null`。
