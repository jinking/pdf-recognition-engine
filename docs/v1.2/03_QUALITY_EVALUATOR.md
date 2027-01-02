# PDF Recognition Engine V1.2 — Quality Evaluator

- 代码位置：`src/pdf_recognition_engine/quality/`
  - `models.py`：`Finding`、`DimensionReport`、`QualityReport`、`DIMENSIONS`、`content_not_measured()`
  - `evaluator.py`：`evaluate_page_quality(page, features, *, assets, fallback_available, budget_remaining) -> QualityReport`
  - `policy.py`：`decide_action()`、`overall_status()`、`QUALITY_POLICY_VERSION = "1.0.0"`
  - `text_quality.py` / `structure_quality.py` / `table_quality.py` / `formula_quality.py` / `reading_order.py` / `coordinate_quality.py` / `asset_quality.py`：七个维度各自独立产生 `DimensionReport`
- 约束：评估器**不调用任何 Provider**，只检查页面记录、预检特征、资产表与 Block/Region 关系。

## 1. 输出结构

```json
{
  "page_number": 1,
  "dimensions": {
    "text":            {"dimension": "text", "status": "pass|warning|fail|not_applicable", "findings": [{"code","severity","message"}], "engineering_indicators": {...}, "content_indicators": {"status": "not_measured", "reason": "..."}},
    "structure":       {...},
    "table":           {...},
    "formula":         {...},
    "reading_order":   {...},
    "coordinate":      {...},
    "asset":           {...}
  },
  "overall_status": "pass|warning|fail|not_applicable",
  "hard_failures": ["..."],
  "warnings": ["..."],
  "recommended_action": "accept|retry|escalate|partial|review",
  "quality_policy_version": "1.0.0",
  "decision_reasons": ["..."]
}
```

- 七个维度互相独立：一个维度的 `pass` 不会掩盖另一个维度的 `fail`；不存在把多维度压成一个分数的逻辑。
- `overall_status` 只是状态聚合（任一 `fail` → `fail`；否则任一 `warning` → `warning`；全部 `not_applicable` → `not_applicable`；否则 `pass`），不参与掩盖。
- 所有维度的 `content_indicators` 恒为 `{"status": "not_measured", "reason": "Requires human-verified ground truth; provider confidence/scores are never treated as recognition accuracy."}`。Provider 的 `recognition_score` 只保留在 Region 字段中，不进入质量结论。

## 2. 工程可验证指标 vs 内容识别质量指标

| 类别 | 含义 | V1.2 中的处理 |
|---|---|---|
| 工程可验证（engineering） | 页面/块/表/公式/坐标/资产引用是否自洽、结构是否可解释 | 由七维度评估器直接计算并给出 `pass/warning/fail` |
| 内容识别质量（content） | 文字是否识别正确、数字是否准确、表格单元格文字是否正确、公式 LaTeX 是否正确 | 评估器内**不计算**；只能由 Benchmark 用带标注的 Ground Truth 计算（CER、数字字段准确率、单元格准确率、公式精确匹配等），且必须标注指标可计算/不可计算 |

## 3. 各维度检查项

### 3.1 Text（`text`）

- `expected_text_missing`：预检显示页面应有文字（原生文本、扫描文字特征等）但最终无任何文本。
- `empty_text_blocks`：存在文本块但全为空；若页面本就不需要文字（如纯图）则为 `warning`。
- `no_text_content`（warning）：页面无文本但存在表格/公式/图形块。
- `replacement_characters`：`\ufffd` 占字符比例 ≥ 0.10 → `fail`；> 0 且 < 0.10 → `warning`。
- `control_characters`（warning）：包含异常控制字符。
- `possible_text_loss`（warning）：预检可提取字符数与输出文本量差异显著，提示可能丢字。

### 3.2 Structure（`structure`）

- `no_content_blocks`：无任何 Block。
- `missing_block_id` / `duplicate_block_id`：Block ID 缺失或页内重复。
- `invalid_block_type`：Block 类型不在 Schema 枚举内。
- `table_payload_missing` / `formula_payload_missing`：Block 类型为 table/formula 但缺少对应载荷。
- `unclassified_blocks`（warning）：存在类型为 `unknown` 的块。

### 3.3 Table（`table`）

- `table_candidate_not_recovered`：预检存在表格候选（`table_candidate_count > 0`）但页面没有任何表格 Block。
- `table_invalid_structure`：行/列数非法或缺少 cells。
- `table_payload_missing`：table Block 无 `table` 载荷。
- `table_cell_index_out_of_range`：单元格 `row_index/column_index` 越界。
- `table_empty_cells`：表格所有单元格为空（fail）；部分为空为 `table_empty_cells_present`（warning）。
- 仅当页面没有表格候选且没有表格/公式/图形块（或没有表格候选且无表格 Block）时为 `not_applicable`。

### 3.4 Formula（`formula`）

- `formula_candidates_not_recovered`：预检存在公式/数学特征候选但没有任何公式 Block。
- `formula_payload_missing`：formula Block 无载荷。
- `formula_unrecognized`（warning）：公式 Block 缺少 LaTeX 或可读文本。
- 有公式候选或公式块时适用，否则 `not_applicable`。

### 3.5 Reading Order（`reading_order`）

- 列感知检测：`detect_column_gutters(page_width, blocks)` 统计页面垂直空白带（ gutter ），排除 figure 与宽度 ≥ 页宽 65% 的全宽块；至少 4 个 box、左右两侧各 ≥ 2 个 box、最小间隙 `max(8pt, 5% 页宽)` 才判定为多栏。
- `order_blocks_column_major(blocks, page_width)`：全宽块作为分带边界，带内按列主序排序。
- 检查：`reading_order_invalid` / `reading_order_duplicate`（`fail`）；`multi_column_reading_order_risk`（检测到多栏且当前顺序不是列主序，`warning`）；`reading_order_visual_risk`（预检标记 `reading_order_risk` 但未检测到 gutter，`warning`）。
- 原生 PDF 提取（`native_pdf.extract_native_page`）在 V1.2 使用列感知排序，双栏原生页可按列读出正确顺序（见 `tests/unit/test_quality_evaluator.py`）。

### 3.6 Coordinate（`coordinate`）

- 页面几何非法（宽/高非正或非有限）：`coordinate_invalid_page_geometry`。
- 块/region 坐标非数值或 NaN/Inf：`coordinate_non_finite`；结构非法：`coordinate_invalid_box`。
- 坐标越界：块 bbox 超出页面边界 → `coordinate_out_of_bounds`；Region 的原始 `provider_bbox` 越界且对齐未验证 → `warning region_coordinate_unverified`，已声明对齐验证 → `fail`。
- `block_bbox_missing`（warning）：块缺少 bbox。
- 纯文本 Region（`bbox` 与 `provider_bbox` 均为 `null`，例如 PaddleOCR markdown 图片引用）不参与坐标越界/对齐检查；`normalize_region()` 已将其 `coordinate_system` 记为 `unknown`、`alignment_status` 记为 `not_applicable`，因此不会产生 `region_coordinate_unverified` 噪声。
- `engineering_indicators` 记录 checked/invalid/out-of-bounds 数量，供报告引用。

### 3.7 Asset（`asset`）

- Region 引用不存在的 `source_asset_id` / `provider_payload_asset_id` / `crop_asset_id` → `asset_reference_missing`。
- Block 的 `region_ids` 为空（非 figure 类）或 Region 所属页不一致 → `block_region_relation_missing`。
- Block 引用的 Region 不存在、或存在无来源 Region（无 provider/source_asset_id）→ 失败。
- Provider 返回了结果但页面未注册页面渲染/输入资产 → 失败。

## 4. 决策策略（`policy.decide_action`，版本 1.0.0）

输入：七个 `DimensionReport`、`page_status`、`fallback_available`、`budget_remaining`、`native_text_preserved`。

1. **存在 hard failure**
   - 若失败码属于 `ESCALATION_FAILURE_CODES`（`expected_text_missing`, `no_content_blocks`, `table_candidate_not_recovered`, `table_empty_structure`, `formula_candidates_not_recovered`, `coordinate_out_of_bounds`, `coordinate_non_finite`, `coordinate_invalid_box`, `region_coordinate_unverified`, `block_region_relation_missing`）且 `fallback_available` 且 `budget_remaining > 0` → `escalate`（reason `hard_failure_escalation:<dimension:code>,...`）。
   - 否则：`page_status == "partial"` 且失败不只是 `expected_text_missing` → `partial`；否则 `review`（并记录原因：`no_fallback_provider_configured_for_failure` / `page_budget_exhausted_for_failure` / `hard_failure_requires_human_review`）。
2. **无 failure、存在 warning**
   - 若警告码属于 `ESCALATION_WARNING_CODES`（`multi_column_reading_order_risk`, `table_candidate_not_recovered`, `region_coordinate_unverified`）且可升级且 **不是** 原生文本已保留 → `escalate`（`warning_escalation:...`）。
   - 若原生文本已保留（`route == "native_pdf"` 且存在非空文本块）→ 不升级，写 `native_text_preserved_warning_not_escalated` → `review`。
   - 其余 warning → `review`（`warning_recorded_requires_review`）。
   - **Warning 不等于 Fail**：warning 默认只要求人工复核；只有显式列入升级白名单且候选/预算允许时才升级。
3. **无 failure / warning**
   - `page_status == "completed"` → `accept`；`partial` → `partial`；否则 `review`。

`recommended_action == "retry"` 为保留枚举值：当前质量策略不产生 `retry`（传输级重试由 Provider 调用层在同一次 attempt 内完成并计入 `transport_retry_count`），为后续策略版本预留。

## 5. 引擎集成

- `orchestration/page_processor.py` 在每次得到候选页面记录后调用 `_evaluate_record()`（`budget_remaining = max(0, plan.max_attempts - 已尝试路由数)`），根据 `recommended_action` 决定继续升级或返回。
- `orchestration/document_runner.py` 对未带 `quality_report` 的页面（例如缓存复用的旧完成页或占位页）兜底评估（`fallback_available=False, budget_remaining=0`），并把 `quality_overall_status`、`recommended_action`、`quality_policy_version` 写入兼容的 `page.quality`；`recommended_action != "accept"` 时 `quality.needs_review = True`；`text_completeness_status == "fail"` 且 `status == "completed"` 的页面降级为 `partial`。
- `output/document.py: build_document_json()` 的 `quality_summary` 增加 `human_review_status`、`quality_policy_version`、`pages_by_recommended_action`、`pages_with_hard_failures`，并保留原有 `status/pages_passed/pages_failed/pages_needing_review/warnings`。
- 失败与升级轨迹保存在 `page.routing_trace`：`attempted_routes`、`escalations[]`、`transport_retry_count`、`failure_types{transport_or_service, invalid_result, quality_below_bar}`、`final_action`、`final_overall_status`、`final_hard_failures`、`final_warnings`、`decision_reasons`。

## 6. 测试

`tests/unit/test_quality_evaluator.py`（17 个用例）覆盖：

- clean 页面：table/formula/reading_order 为 `not_applicable`，其余 `pass`，`recommended_action == "accept"`；`quality_report` 通过 V1.2 `validate_document`；`content_indicators` 为 `not_measured`。
- 单维度失败不被其他维度掩盖（如 `table_candidate_not_recovered` → `fail` + `review`）。
- 文本缺失/替换字符/控制字符/潜在丢字；结构重复 ID/非法类型；表格候选未恢复/空表/越界/缺载荷；公式候选未恢复/缺 LaTeX/有 LaTeX；坐标越界/NaN/非法/未验证对齐；资产引用缺失/Region-Block 关系缺失/无来源 Region。
- 双栏 gutter 检测、列主序验证、行主序判为 `multi_column_reading_order_risk`、预检多栏但无 gutter 的 `reading_order_visual_risk`。
- `decide_action` 全部分支与原生文本 warning 不升级（OCR 页 warning 仍升级）。
- 与 `run_document()` 端到端：每页挂载 `quality_report` 与 `routing_trace`。
