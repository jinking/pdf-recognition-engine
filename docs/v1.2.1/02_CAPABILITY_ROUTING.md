# V1.2.1 能力感知路由（Capability-Aware Routing）

状态：已实现并有测试覆盖（`tests/unit/test_v121_capability_routing.py`，9 个用例）。
规则版本：`ROUTING_RULES_VERSION = "1.5.0"`（`routing/policies.py`）。V1.2 为 1.4.0。

## 1. 能力模型（§3.1）

新模块 `routing/capabilities.py` 为每个可执行路由声明实际能力，全部 6 种能力：
`text_recognition`、`table_structure`、`formula_recognition`、`reading_order`、
`layout_detection`、`coordinate_extraction`。

声明必须有适配器代码路径或真实运行证据支撑，不允许凭 Provider 名称推断：

| 路由 | vendor | 声明能力 | 不声明（关键限制） | 证据来源 |
| --- | --- | --- | --- | --- |
| `native_pdf` | pymupdf | text/table_structure/reading_order/coordinate | formula、layout | `native_pdf.extract_native_page`（PyMuPDF 文本+`find_tables`+列感知阅读顺序） |
| `pdfplumber` | pdfplumber | text/table_structure/coordinate | formula、layout、reading_order | `native_pdf._extract_pdfplumber_tables` |
| `paddle_text_ocr` | paddleocr | text/coordinate | table_structure、formula、reading_order | PaddleOCR PP-OCR 行输出仅有段落块+bbox；真实 31 页运行无表格单元格 |
| `paddle_structure` | paddleocr | text/layout/coordinate | **table_structure、formula、reading_order** | 适配器把 `table_res_list` 空单元格注册为不支持（`test_structure_table_res_list_is_never_reported_as_supported`）；formula 仅注册 region 不成块；真实运行表格单元格从未被验证 |
| `mineru_vlm` | mineru | text/table_structure/formula/reading_order/layout/coordinate | —（附局限说明） | MinerU adapter typed blocks + HTML 表格解析 + LaTeX 公式块 + 显式 reading_order；真实运行 22 个含单元格表格块 |
| `mixed` | —（伪路由，非 Provider） | 无声明（`NON_PROVIDER_ROUTES`） | — | 仅是页面级标签，不可被升级为目标 |

关键点：`paddle_structure` 在 V1.2 中被当成表格/公式恢复候选（`ESCALATION_CAPABILITIES["mineru_vlm"]` 含 paddle_structure），V1.2.1 依据适配器与真实运行证据**不再声明** table_structure 与 formula_recognition，因此不会再为表格/公式失败调用它。

## 2. 失败类型 → 恢复能力映射（§3.2）

`quality/policy.py`（`QUALITY_POLICY_VERSION = "1.1.0"`）新增：

```python
FAILURE_TYPE_TO_CAPABILITY = {
    "text_missing":            "text_recognition",
    "table_structure_missing": "table_structure",
    "formula_missing":         "formula_recognition",
    "reading_order_error":     "reading_order",
    "coordinate_anomaly":      "coordinate_extraction",
}
```

- 普通 Warning（如 `control_characters`、`replacement_characters`）不映射任何能力 → 不触发自动升级。
- `required_capabilities(dimensions)` 从七维度报告中推导升级所需能力集合；
  `escalation_requirements(dimensions)` 逐条给出 `{dimension, finding_code, failure_type, required_capability, severity}`。
- `QualityReport` 新增 `required_capabilities` 字段，全部动作理由可追溯到具体能力需求。

## 3. 升级决策（§3.3）

`routing/executor.py` 新增 `select_capable_candidate(plan, attempted, providers, required_capabilities)`：
只从 `plan.fallbacks` 中选择"已声明全部所需能力"的候选；不具备能力的候选**不会被调用**，
检查过程记录为可解释的 checks：

```json
{
  "route": "paddle_text_ocr",
  "configured": true,
  "required_capabilities": ["formula_recognition"],
  "target_capabilities": ["text_recognition", "coordinate_extraction"],
  "missing_capabilities": ["formula_recognition"],
  "eligible": false,
  "check_reason": "capability_mismatch"
}
```

每次升级/保留决策经 `record_escalation()` 写入 `routing_trace.escalation_decisions`，字段包括：
`source_provider`、`target_provider`、`failure_type`、`content_failure_type`、`dimension`、
`required_capability`、`target_capability`、`decision`（`escalate`/`review`）、`decision_reason`。
只有真正切换 Provider 的决策才进入 `escalations`（Provider 调用与升级计数保持精确）。

候选无目标恢复能力时：**保留现有结果、`decision="review"`**，不为走完升级流程而调用无关 Provider
（真实用例：`test_native_table_failure_does_not_call_incapable_paddle_fallback`，`paddle.calls == 0`）。

预算约束不变：`MAX_PROVIDER_ATTEMPTS_PER_PAGE = 2`、`MAX_ESCALATIONS_PER_PAGE = 1`；
`select_capable_candidate` 同样受 `plan.max_attempts` 限制，不循环调用。

## 4. 唯一路由事实来源（§3.4）

- `routing/policies.py::route_candidates(primary, features)` 是唯一的候选序列来源；
  `RouteDecision.candidates` 与 `RoutePlan.fallbacks` 都从它派生（`planner.build_route_plan`
  优先使用 `decision.candidates`，二者不可能再漂移）。
- `RouteDecision` 只记录初始路由判断；实际执行计划一律由 `RoutePlan` 提供。
- 测试：`test_route_decision_candidates_and_route_plan_share_one_source` 覆盖 8 种预检特征组合。

## 5. 引擎集成

`orchestration/page_processor.py::process_page` 的每次质量评估都传入
`planned_fallbacks` 与 `provider_capabilities`；`quality/evaluator.evaluate_page_quality` 在
fallback 可用但其声明能力不覆盖需求时置 `capability_gap`，`decide_action` 给出
`no_capable_fallback_for:<capability>` 理由并降级为 `review`（不 escalate）。
