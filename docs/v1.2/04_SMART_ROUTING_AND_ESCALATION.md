# PDF Recognition Engine V1.2 — 智能路由与质量驱动升级

- 代码位置：`src/pdf_recognition_engine/routing/`
  - `policies.py`：`ROUTING_RULES_VERSION = "1.4.0"`、`RouteDecision`、`route_page()`、升级能力矩阵、`escalation_candidates()`、`MAX_PROVIDER_ATTEMPTS_PER_PAGE = 2`、`MAX_ESCALATIONS_PER_PAGE = 1`
  - `planner.py`：`RoutePlan`、`build_route_plan()`、`build_forced_route_plan()`、`plan_route()`
  - `executor.py`：三类失败常量、`classify_provider_exception()`、`result_failure_type()`、`next_escalation_candidate()`、`new_routing_trace()`、`record_escalation()`、`count_failure()`
- 执行位置：`orchestration/page_processor.py: process_page()`

## 1. RoutePlan

每页在调用 Provider 前生成并随页面输出（`page.route_plan`、`processing.pages[].route_plan`）：

```json
{
  "primary": "paddle_text_ocr",
  "fallbacks": ["mineru_vlm"],
  "task_type": "text_ocr",
  "max_attempts": 2,
  "retry_policy": {
    "transport_retries_setting": "max_provider_retries",
    "transport_retries_counted_separately_from_escalation": true,
    "backoff": "exponential",
    "retry_same_provider_only": true,
    "forbid_provider_cycles": true
  },
  "escalation_conditions": ["block_region_relation_missing", "...", "multi_column_reading_order_risk", "..."],
  "budget_policy": {
    "max_provider_attempts": 2,
    "max_escalations": 1,
    "per_page": true,
    "allow_repeat_provider": false,
    "allow_native_text_merge": true
  },
  "reason": "Saved text OCR route for scanned page ...",
  "rules_version": "1.4.0"
}
```

- `max_attempts = min(1 + min(len(fallbacks), 1), 2)`：无论列了多少候选，最多 1 次主调用 + 1 次升级调用。
- `escalation_conditions` 为质量策略的 `ESCALATION_FAILURE_CODES | ESCALATION_WARNING_CODES` 排序列表，与 `quality/policy.py` 单一来源。
- 强制单引擎模式（Benchmark 用，`run_document(..., route_override=...)`）：`build_forced_route_plan()` 生成 `fallbacks=()`, `max_attempts=1`, `allow_native_text_merge=false`，`route_decision.reason` 为 `Benchmark forced single-engine mode: <route>`。

## 2. 初始路由（能力路由，沿用 1.3.0 阈值逻辑）

`route_page(features, source_type)` 输出 `RouteDecision(route, task_type, reason, candidates, score, rule_version="1.4.0")`：

| 页面类型 | 条件（自上而下短路） | 首选路由 |
|---|---|---|
| 扫描 PDF / 独立图片 | `layout_complexity_score >= 30` | `mineru_vlm` |
| | 存在 `table_candidate_count` | `paddle_structure` |
| | `layout_complexity_score >= 20` | `paddle_structure` |
| | 其他 | `paddle_text_ocr` |
| `source_type == "hybrid"` | — | `mineru_vlm` |
| 原生文字通过（`native_text_passes`） | `layout_complexity_score >= 60` | `mineru_vlm`（原生文本作为回退保留） |
| | `< 60` | `native_pdf` |
| 原生文字未通过（文本型） | `layout_complexity_score >= 40` | `mineru_vlm` |
| | 存在表格候选或 `score >= 20` | `paddle_structure` |
| | 其他 | `paddle_text_ocr` |

阈值是本地预检校准值（依据 OCR_Test_Set_V1 的预检分数与路由夹具，非人工识别准确率验证）；不得凭分数覆盖强制升级信号。1.4.0 未改动 `route_page` 的判定逻辑，只在其上增加可执行计划与质量门禁。

## 3. 升级能力矩阵（`ESCALATION_CAPABILITIES`）

| 主路由 | 候选升级顺序 |
|---|---|
| `paddle_text_ocr` | `mineru_vlm` |
| `paddle_structure` | `mineru_vlm` |
| `native_pdf` | `mineru_vlm` |
| `mineru_vlm` | `paddle_structure` → `paddle_text_ocr`（无表格候选时仅 `paddle_text_ocr`） |
| `mixed` | `paddle_structure` → `paddle_text_ocr` |

- 候选先按能力矩阵、再过滤本次已尝试路由与未配置 Provider；`next_escalation_candidate()` 同时检查 `len(attempted_routes) < plan.max_attempts`。
- 不允许引擎间循环：已尝试过的路由不会再进入候选（含 `A→B→A`），且 `allow_repeat_provider=false`、`max_attempts ≤ 2`。

## 4. 三类失败分开记录

| 类别 | `failure_type` | 触发 | 动作 |
|---|---|---|---|
| A 网络/服务失败 | `transport_or_service` | `ProviderError` 可重试（503/超时/限流等）；不可重试的 4xx/配置阻塞也归此类但不重试；Provider 未配置（`BLOCKED_EXTERNAL_CONFIGURATION`） | 同一 Provider 内重试（`max_provider_retries`，指数退避），重试次数记入 `transport_retry_count`；耗尽后有候选则升级并记 `failure_type=transport_or_service` |
| B Provider 返回无效结果 | `invalid_result` | `result.status != "success"` 或无 blocks；`ProviderError` 的错误码为 `provider_partial_result` 或前缀 `invalid_result` / `invalid_response` / `empty_result` / `adapter_` / `unsupported_`；Adapter 抛出未预期异常 | 不在同一 Provider 重试；有候选立即升级 `failure_type=invalid_result` |
| C 成功但内容质量不达标 | `quality_below_bar` | `evaluate_page_quality()` 给出 `recommended_action="escalate"`（hard failure 或可升级 warning，且存在候选与预算） | 升级到下一候选，记录 `quality_action`/`quality_overall_status` 于成功 attempt 与 `routing_trace` |

每次尝试（`processing_attempts[]`）都带 `failure_type`（成功且可用为 `null`）、`status`、`error_code`、`quality_action`、`quality_overall_status` 等字段；被取代或失败的尝试及其原始 payload 全部保留。

`routing_trace`（每页）：

```json
{
  "rules_version": "1.4.0",
  "primary": "mineru_vlm",
  "planned_fallbacks": ["paddle_text_ocr"],
  "max_attempts": 2,
  "attempted_routes": ["mineru_vlm", "paddle_text_ocr"],
  "escalations": [{"from": "mineru_vlm", "to": "paddle_text_ocr", "failure_type": "quality_below_bar",
                   "quality_action": "escalate", "decision_reasons": ["..."], "hard_failures": ["..."], "warnings": []}],
  "transport_retry_count": 0,
  "failure_types": {"transport_or_service": 0, "invalid_result": 0, "quality_below_bar": 1},
  "final_action": "review",
  "final_overall_status": "fail",
  "final_hard_failures": ["..."],
  "final_warnings": [],
  "decision_reasons": ["..."]
}
```

## 5. 自动升级主流程

```text
Preflight → Route Planner(plan_route) → Primary Provider
   → Quality Evaluator(evaluate_page_quality)
   → Quality Decision(decide_action)
       ├─ accept  → 返回（completed, accept）
       ├─ partial → 返回（保留已得内容，标记 partial）
       ├─ review  → 返回（保留内容与失败原因，needs_review=true）
       └─ escalate（有候选且预算允许）
             → 若有下一候选：记录 escalation(failure_type) → 调用下一 Provider → 再评估
             → 无下一候选/预算耗尽：返回最佳成功结果或失败记录（不丢页）
```

补充规则：

1. **原生文字保护**：`native_pdf` 拿到文本后先评估；只有 hard failure 且存在候选且预算允许才升级到 `mineru_vlm`，升级后经 `_merge_native_and_provider_blocks()` 保留原生文本与正确阅读顺序，页面 `route="mixed"`；warning 级问题不触发 OCR（`native_text_preserved_warning_not_escalated`）。
2. **非原生路由的原生回退**：仅当 `allow_native_merge=True`（非强制模式）且预检 `native_text_passes` 为真时，先提取原生文本作为 fallback；Provider 成功后合并；Provider 全部失败时以 `native_pdf` + `partial` 返回原生文本（若之前已尝试原生路由则返回 `native_pdf`/`partial` 空内容）。
3. **全部失败**：页面 `status="failed"`，`route` 保留初始 `decision.route`，`route_plan` 与 `routing_trace`、全部 attempts 保留；不会因单页失败重跑整份文档；checkpoint 中未处理页以 `status="skipped"` 占位。
4. **已有最佳成功但升级后仍失败**：返回 `best_success` 的页面记录（使用最终 `fallback_available=False` 重新评估），保证不会因为升级失败而丢掉已成功识别的结果。
5. **传输重试 vs 升级**：传输重试发生在 `_call_provider` 内部（同一 provider、同一路由），只增加 `transport_retry_count`；升级是更换路由，写 `escalations[]` 并消耗 `max_attempts` 预算。两者独立计数。
6. **缓存复用**：断点续跑时 `route_signature` 含主路由、任务类型、规则版本、Provider endpoint/model/api_version 与 fallbacks 签名；路由或配置变化会使旧缓存失效。

## 6. 测试（`tests/unit/test_v12_routing.py`，8 个用例）

- `RoutePlan` 9 字段齐全、通过 `document.v1.2.schema.json` 的 `$defs.routePlan` 校验、确定性、`paddle_structure` 表格候选 fallback 为 `mineru_vlm`、`max_attempts=2`。
- `next_escalation_candidate` 遵守预算、未配置 Provider 过滤、已尝试路由禁止。
- 传输失败在同一 Provider 重试后成功（attempts `["failed","success"]`，trace `transport_retry_count=1`、`failure_types.transport_or_service=1`）。
- 传输重试耗尽后升级一次（Paddle 2 次 503 → MinerU；attempts provider `["paddle_text_ocr","paddle_text_ocr","mineru"]`，1 次 escalation）。
- 无效结果（成功但无 blocks）→ `invalid_result` 升级，保留所有 attempts。
- 质量失败（数学公式页 MinerU 未恢复公式）→ `quality_below_bar` 升级一次到 Paddle；attempts 数等于 `max_attempts`，各 Provider 仅调用 1 次。
- 禁止循环与有界调用：Paddle 返回 `invalid_result_jsonl`（不可重试）→ 仅升级一次到 MinerU 成功，不回到 Paddle。
- 原生页表格候选质量失败 → 升级 MinerU 并保留原生文本（attempts `["pymupdf","mineru"]`，`route="mixed"`，escalation `failure_type=quality_below_bar`）。

历史行为回归：`tests/unit/test_engine_routing.py`、`tests/unit/test_data_integrity.py`、`tests/integration/test_end_to_end_offline.py` 等全部通过（见测试报告）。
