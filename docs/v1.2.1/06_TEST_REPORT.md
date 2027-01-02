# V1.2.1 测试报告

## 1. 执行环境

| 项 | 值 |
| --- | --- |
| 分支 / 基线 | `fix/v1.2.1-routing-arbitration`（基于 PR #3 head `3358e38`） |
| Python 3.12 | venv（主仓库 `.venv`），pytest + ruff |
| Python 3.11 | `/tmp/pr-v12-venv311`（`uv venv` + `uv pip install -e ".[dev]"`） |
| 工作区 | 独立 git worktree（主仓库与 PR #2 未触碰） |

## 2. 工程回归结果（最终状态）

| 检查 | 命令 | 结果 |
| --- | --- | --- |
| Ruff | `python -m ruff check src tests` | **All checks passed!** |
| 全量 pytest（3.12） | `pytest -q` | **237 passed, 10 skipped**（31.75s） |
| 全量 pytest（3.11） | 同上（3.11 venv） | **237 passed, 10 skipped**（37.47s） |
| Wheel 构建 | `python -m build --wheel` | 成功（见 §5） |

10 个 skipped 与 V1.2 完全一致（`P0 audit evidence is not present in this checkout`，
5 个 `test_engine_v11_pipeline.py` + 5 个 `test_real_provider_outputs.py`），
**未隐藏、未放宽、未删除**。

## 3. 测试构成（相对 V1.2 的 216 个）

V1.2 基线 216 passed；V1.2.1 新增 21 个用例至 237 passed（含 1 个行为变化改造用例）：

### 3.1 新增 `tests/unit/test_v121_capability_routing.py`（9 个）

- `test_every_route_declares_evidence_backed_capabilities`：能力全集、证据/厂商必填、
  伪路由 `mixed` 不出现在声明表、Paddle 两个任务模式的能力差异（按适配器证据）。
- `test_failure_types_map_to_required_capabilities`：五类内容失败 → 能力映射；
  warning-only 不产生升级需求；普通替换字符失败不映射能力。
- `test_route_decision_candidates_and_route_plan_share_one_source`：8 组预检特征下
  `RouteDecision.candidates == (route, *plan.fallbacks) == route_candidates(...)`。
- `test_select_capable_candidate_skips_providers_without_required_capability`：
  能力不匹配跳过、匹配选中、预算耗尽拒绝。
- `test_native_table_failure_does_not_call_incapable_paddle_fallback`：真实 PDF +
  monkeypatch 预检表格候选；`paddle.calls == 0`；decision 完整记录
  （required_capability=table_structure、target_capability=false、decision=review）。
- `test_unconfigured_primary_escalates_only_to_capable_fallback`：未配置的 primary
  只会升级到有能力声明的已配置 fallback。
- `test_next_escalation_candidate_unchanged_for_legacy_callers`：旧 API 兼容。
- `test_routing_trace_records_full_escalation_decision_fields`：升级决策 7 个必备字段。
- `test_capability_gap_demotes_escalation_to_review`：fallback 存在但无能力 →
  `recommended_action=="review"` 且理由含 `no_capable_fallback_for`。

### 3.2 新增 `tests/unit/test_v121_result_arbitrator.py`（8 个）

任务书场景 A–E 全覆盖（见 `03_RESULT_ARBITRATION.md` §4）+ 阅读顺序部分映射、
ID 去重、决策字段完整性。

### 3.3 新增/调整 `tests/unit/test_v12_benchmark.py`（+6）

- `test_numeric_metrics_report_precision_recall_f1_and_error_counts`
- `test_formula_missing_and_extra_formulas_are_counted_as_errors`
- `test_table_matching_is_one_to_one_between_gt_and_predictions`
- `test_reading_order_reports_match_coverage_not_only_matched_pairs`
- `test_every_metric_group_records_gt_source_and_availability`
- `test_provider_comparison_does_not_pick_a_best_engine_on_all_zero_ties`
- 改造：`test_quality_failure_after_successful_primary_escalates_once` →
  `test_quality_failure_without_capable_fallback_keeps_primary_and_marks_review`
  （V1.2 中该场景会调用 paddle 降级替换；V1.2.1 正确行为是保留 MinerU 结果并 review）
  ；four-mode 夹具的 smart_routing 断言更新为能力感知行为（asset 失败无恢复能力 →
  不调用 fallback，escalation_count==0）；`benchmark_version` 断言升为 1.2.1。

### 3.4 其余调整

- `tests/unit/test_quality_evaluator.py`：策略版本断言改用常量
  `QUALITY_POLICY_VERSION`（1.1.0）；引擎集成断言补充 `required_capabilities`。
- `tests/unit/test_version_contract.py`：`ENGINE_VERSION == "1.2.1"`。

## 4. 关键行为验证（对应 §7 必须重点验证项）

| 验证项 | 证据 |
| --- | --- |
| MinerU 较好正文不被 Paddle 无条件替换 | 场景 A 单测 + `test_quality_failure_without_capable_fallback_keeps_primary_and_marks_review`（paddle.calls==0，route 保持 mineru_vlm） |
| 不具备目标恢复能力的 Provider 不被调用 | `test_select_capable_candidate_*`、`test_native_table_failure_*`、`test_capability_gap_demotes_escalation_to_review` |
| 智能路由不因调用次数多而自动获得更高评价 | 报告比较只按指标值；`_best_mode` 并列（含全零）返回 `best_mode=null`；routing-analysis 仅陈述调用/升级计数 |
| 无 GT 的能力不参与最佳引擎排名 | 维度级 `not_available/partial` + `gt_source`；`comparison` 只池化有 GT 样本；`provider-comparison.json.notes` 重申 |

## 5. 其他验证

- Wheel：`python -m build --wheel` 产出 `pdf_recognition_engine-1.2.1-py3-none-any.whl`，
  含 `routing/capabilities.py`、`orchestration/result_arbitrator.py` 与全部 V1.2 模块。
- 离线重评脚本对 V1.2 归档 runs 的 40 行 sample-results 全部重算成功
  （`benchmark-results/ocr-test-set-v1-v121-rescored/`）。
- 真实 Provider 冒烟未重复付费：本轮未发起任何真实 API 调用，行为验证全部基于
  单元/夹具测试与离线回放（符合任务书"优先离线回放"要求）。
