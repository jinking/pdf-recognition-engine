# V1.2.1 识别结果仲裁（Result Arbitration）

状态：已实现并有测试覆盖（`tests/unit/test_v121_result_arbitrator.py`，8 个用例 + 集成断言）。

## 1. 核心原则（§4.1）

新模块 `orchestration/result_arbitrator.py`：

- Provider 调用成功 ≠ 识别质量更好；主引擎结果始终是初始保留结果。
- 备用引擎只允许修复"主引擎质量报告中缺失的目标维度"。
- **不使用 Provider confidence** 比较质量；替换与否只看可验证证据
  （bbox IoU 匹配、文本精确匹配、结构完整性），无证据即保留并标记复核。
- 不存在"最后一次成功的结果自动获胜"。

## 2. 仲裁规则（§4.2）

`arbitrate_page(primary, candidate, target_dimensions, target_capability, page_width, page_height)`
按维度独立仲裁：

| 维度 | 替换（replace）条件 | 保留（preserve）情形 |
| --- | --- | --- |
| 正文（text） | 候选文本与主引擎文本重叠映射且主文本为空/缺失 | 主文本非空即保留（正文保护） |
| 表格（table） | 主表格结构缺失（如空 cells），候选表格有非空 cells | 候选表格同样为空 → `candidate_has_no_recovered_table` |
| 公式（formula） | —（当前无引擎有被验证的 LaTeX 恢复证据链，公式缺失 → unresolved） | 候选无带 LaTeX 公式 → `candidate_has_no_formula_with_latex` |
| 阅读顺序（reading_order） | 主顺序风险 + 候选能一一映射全部主块且顺序更合理 | 任一主块无法映射 → 不替换 |
| 坐标（coordinate） | 主块坐标越界/无效，候选对应块坐标有效 | 只替换无效 bbox，不动文本 |

任何维度被替换前，还要通过 `_primary_dimension_deficient` 检查：主引擎该维度在质量报告中
确为 `fail`/`warning`。两个引擎都成功但无优劣证据时 → `preserve`，理由
`primary_dimension_not_deficient_no_evidence_of_improvement`（场景 E）。

## 3. 结果记录（§4.3）

每个页面新增（V1.2 Schema 向后兼容，均为新增可选字段，`additionalProperties` 允许）：

- `candidate_results`：每个候选的 provider、route、status、quality_overall_status、
  blocks/regions 快照（保留全部候选证据）。
- `selected_result`：最终采纳的 provider/route/task_type、`fallback_provider`、
  三张维度清单。
- `arbitration_decisions`：逐维度决策，字段与升级决策一致
  （source_provider/target_provider/failure_type/required_capability/target_capability/
  decision/decision_reason）。
- `preserved_dimensions` / `replaced_dimensions` / `unresolved_dimensions`。

导入候选块时统一改写 `block_id` / `region_id`（`mineru_vlm_` 前缀 + 去重后缀），
与主引擎块的 ID 空间不冲突；被替换维度的旧候选块不残留在页面块列表，仅存于
`candidate_results` 供追溯。

## 4. 任务书五个场景的回归测试（§4.4）

| 场景 | 测试 | 断言要点 |
| --- | --- | --- |
| A：MinerU 正文好、公式未恢复、Paddle 只有普通 OCR | `test_scenario_a_good_text_with_missing_formula_is_not_downgraded`；集成侧 `test_quality_failure_without_capable_fallback_keeps_primary_and_marks_review`（真实 PDF + 双 Provider 夹具） | MinerU 正文保留；Paddle `calls == 0`；decision=`review`；`required_capabilities=["formula_recognition"]`；`escalations==[]` |
| B：主引擎表格缺失、备用恢复表格 | `test_scenario_b_table_is_adopted_while_primary_text_is_kept` | `replaced_dimensions==["table"]`；正文保留原文；候选 formula 未被带进结果；`selected_result.fallback_provider=="mineru_vlm"` |
| C：备用正文更差但坐标有效 | `test_scenario_c_only_valid_coordinates_are_adopted_primary_text_kept` | 只替换坐标（bbox 修复），文本逐字保留主引擎版本 |
| D：两引擎都不能解决 | `test_scenario_d_unsolved_dimension_keeps_primary_and_marks_review` | `unresolved_dimensions==["formula"]`；无候选时理由 `no_capable_fallback_available`（引擎内为 `fallback_provider_failed_or_no_usable_result`） |
| E：双成功但无优劣证据 | `test_scenario_e_equal_success_never_selects_last_result_without_evidence` | 不默认选最后成功者；`preserve` + `primary_dimension_not_deficient_no_evidence_of_improvement` |

另有 `test_reading_order_replacement_only_when_all_primary_blocks_map`（部分映射不替换）、
`test_imported_candidate_blocks_get_unique_region_and_block_ids`（ID 去重）、
`test_arbitration_decision_records_have_required_fields`（字段完整性）。

## 5. 引擎集成（page_processor）

- 主引擎结果可用后触发升级时，不再整页替换：先 `_arbitrate_and_finish` 按维度仲裁。
- 升级候选失败/无可产块时，保留主引擎结果，把目标维度记为 `unresolved_dimensions`。
- 未触发仲裁的普通页面也带 `candidate_results=[]` 等空字段，保证输出结构一致。
