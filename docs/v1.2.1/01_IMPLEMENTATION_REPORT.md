# V1.2.1 实施报告（§9.1）

基线：PR #3 head `3358e38299a84d2ff6e6ab6f0dea2ed221a9018b`
（分支 `feat/v1.2-quality-routing`）。开发分支：`fix/v1.2.1-routing-arbitration`
（独立 worktree）。本轮版本号：引擎 `ENGINE_VERSION=1.2.1`、质量策略
`QUALITY_POLICY_VERSION=1.1.0`、路由规则 `ROUTING_RULES_VERSION=1.5.0`、
基准 `BENCHMARK_VERSION=1.2.1`。不重新设计架构，不推翻 V1.2。

## 1. 修改文件清单

### 新增（源码）

| 文件 | 内容 |
| --- | --- |
| `src/pdf_recognition_engine/routing/capabilities.py` | 6 项能力定义、`CapabilityDeclaration`、5 个路由的声明表（含证据与局限）、`provider_capabilities` / `missing_capabilities` / `route_supports_capabilities` / `capability_matrix`；伪路由 `mixed` 声明为空 |
| `src/pdf_recognition_engine/orchestration/result_arbitrator.py` | `arbitrate_page` 按维度仲裁、`deficient_dimensions`、`valid_bbox`、候选块 ID 去重导入、`candidate_results`/`selected_result`/`arbitration_decisions`/`preserved/replaced/unresolved_dimensions` |

### 修改（源码）

| 文件 | 变化 |
| --- | --- |
| `routing/policies.py` | `ROUTING_RULES_VERSION=1.5.0`；`route_candidates()` 唯一候选来源；`_make_decision` 统一构造 RouteDecision |
| `routing/planner.py` | `build_route_plan` 优先消费 `decision.candidates`，消除两套候选配置 |
| `routing/executor.py` | `select_capable_candidate`（能力门 + checks 可解释记录）；`record_escalation` 扩展 7 个决策字段；`new_routing_trace` 增加 `escalation_decisions` |
| `routing/__init__.py` | 导出能力 API 与 `select_capable_candidate` / `route_candidates` |
| `quality/policy.py` | `QUALITY_POLICY_VERSION=1.1.0`；`FAILURE_TYPE_TO_CAPABILITY` 五类失败映射；`required_capabilities` / `escalation_requirements`；`decide_action` 接受 `capability_gap`（无能力 fallback 时 escalate→review） |
| `quality/models.py` | `QualityReport.required_capabilities` 字段 |
| `quality/evaluator.py` | `evaluate_page_quality` 接受 `planned_fallbacks` / `provider_capabilities`，计算能力缺口 |
| `orchestration/page_processor.py` | `process_page` 全面接入能力感知升级与按维度仲裁；升级候选失败时保留主结果并记 unresolved；所有页面带仲裁字段 |
| `benchmark_metrics.py` | `numeric_metrics` 输出 TP/FP/FN、P/R/F1（顶层与分类别），保留 `numeric_field_accuracy` 兼容别名 |
| `benchmark_v12_scoring.py` | 表格一对一匹配（`tables_matched`/`table_match_rate`/partial 状态）；公式缺失/多余计数与 P/R；阅读顺序覆盖三元组与 recall/precision；每组 `gt_source`/`method`；`METRIC_METHOD_NOTES` |
| `benchmark_v12.py` | `BENCHMARK_VERSION=1.2.1`；模式级汇总池化 P/R/F1、覆盖、tie 保护（全零并列 `best_mode=null`）；`_measured_entries` 纳入 partial |
| `benchmark_gt.py` | `SampleGroundTruth.gt_source` 属性（标注来源随指标输出） |
| `version.py` | `ENGINE_VERSION=1.2.1` |

### 新增（测试）

`tests/unit/test_v121_capability_routing.py`（9 用例）、
`tests/unit/test_v121_result_arbitrator.py`（8 用例）、
`test_v12_benchmark.py` +6 用例；`test_v12_routing.py` 场景 A 行为改造；
`test_quality_evaluator.py` / `test_version_contract.py` 断言同步。

### 新增（文档与证据）

`docs/v1.2.1/01–08` 八份文档；
`benchmark-results/ocr-test-set-v1-v121-rescored/`（report.json/md、
provider-comparison.json、routing-analysis.json、40 行 sample-results，
离线重评 V1.2 归档 runs，无新 API 调用）；`.gitignore` 增加对应白名单行。

## 2. 核心算法变化

1. **能力感知路由**：升级目标选择从"按路由表顺序取下一个未试候选"改为
   `select_capable_candidate`：候选必须声明全部 `required_capabilities`
   （由七维度失败码经 `FAILURE_TYPE_TO_CAPABILITY` 推导）；无合格候选 →
   保留主结果 + `review`，决策全量落 `escalation_decisions`。
2. **结果仲裁**：主引擎结果为基准，fallback 只允许替换"主报告确认缺失且候选有
   证据恢复"的维度（表格看非空 cells、阅读顺序看全量映射、坐标看 bbox 有效性），
   正文受保护；无证据 → preserve + review。
3. **指标**：数值 P/R/F1、公式 missing/extra 计入错误、表格一对一匹配、
   阅读顺序覆盖率、全零并列不选最佳。

## 3. 提交与 PR

- 分支 `fix/v1.2.1-routing-arbitration` → PR 目标分支 `feat/v1.2-quality-routing`
  （不合并、不碰 main、不碰 PR #2）。提交 SHA 与 PR 链接见最终交付答复与
  `08_ACCEPTANCE_REPORT.md`。
- 回归：ruff 全绿；Python 3.11/3.12 全量 pytest 各 **237 passed, 10 skipped**
  （10 个既有 P0 审计证据 skip 原样保留）；wheel 构建成功。
