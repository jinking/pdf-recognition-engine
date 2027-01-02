# PDF Recognition Engine V1.2 — 架构变更说明

- 基线：V1.1 `main` @ `52fc153040cc783add93e4e84dde5f6cbe6ab730`
- 开发分支：`feat/v1.2-quality-routing`
- 引擎 / Schema / Manifest 版本：`1.2.0`（`src/pdf_recognition_engine/version.py`）
- 路由规则版本：`1.4.0`；质量策略版本：`1.0.0`
- 定位变化：从"按预检特征选择 OCR Provider 并调用"升级为"调用后必须经过工程完整性 + 内容质量验证，再决定接受、重试、升级或复核"的闭环识别引擎。

## 1. 核心原则

1. **Provider 返回 success 不等于页面识别成功**。`parse_page` 返回成功只代表传输与解析完成；页面是否可用由 `quality.evaluate_page_quality()` 的七个独立维度决定。
2. **不制造准确率**。Provider 的 `recognition_score` / confidence 只作为 Region 上的原始字段保留（`score_status` 标明来源），绝不换算为准确率；内容识别质量只能由带人工核验/官方标注的 Ground Truth 计算。`content_indicators` 字段固定为 `{"status": "not_measured", "reason": ...}`。
3. **不静默丢页、不静默覆盖原生文本**。任何失败页保留 `status`、失败原因、所有尝试记录与原始 Provider 证据。
4. **版本独立**。引擎版本、Schema/Manifest 版本、Adapter 版本、路由规则版本、质量策略版本分别演进，写进输出以便复现。

## 2. 目标结构落地情况

| 任务书目标 | 实际位置 | 说明 |
|---|---|---|
| `engine.py` | `src/pdf_recognition_engine/engine.py` | 保留 `run_document` 与历史测试依赖的符号（`_merge_native_and_provider_blocks`、`analyze_pdf_page`、`verify_asset_consistency` 等）作为兼容门面 |
| `orchestration/document_runner.py` | 同路径 | 文档级编排：ingest、断点续跑指纹、逐页 checkpoint、Schema 校验、资产一致性校验、发布 |
| `orchestration/page_processor.py` | 同路径 | 页面级编排：原生提取 / Provider 调用 / 重试与升级循环 / 原生文本合并 / 质量挂载 |
| `routing/policies.py` | 同路径 | 能力路由表 `route_page`、升级能力矩阵、`RouteDecision` |
| `routing/planner.py` | 同路径 | `RoutePlan`、`plan_route()`、`build_forced_route_plan()` |
| `routing/executor.py` | 同路径 | 失败分类、升级候选与预算判定、`routing_trace` 记录 |
| `quality/*` | 同路径 | 七维度评估器、`QualityReport`、版本化决策策略 |
| `models/document.py|page.py|region.py|block.py` | 同路径 | V1.2 数据模型：语义校验、V1.0/V1.1→V1.2 迁移、页内 Region 归一化 |
| `output/publisher.py|manifest.py` | 同路径 | `output.py` 拆为包：`document.py`（Document 组装/页面质量信号）、`manifest.py`（Manifest 组装）、`publisher.py`（原子写入） |
| `benchmark_*.py` | 同路径 | V1.2 基准：GT 加载、指标原语、单样本评分、四模式 runner 与报告 |
| `schemas/document.v1.2.schema.json` | 同路径 | V1.2 Schema；打包时随 wheel 分发 |

`src/pdf_recognition_engine/output.py` 已删除并替换为同名包，`from pdf_recognition_engine.output import ...` 的旧导入保持不变。

## 3. 单页处理流程（V1.2）

```text
Ingest/Render
  → Preflight(features)                         # 不变，feature_version 1.3.0
  → plan_route(features, source_type)            # RouteDecision + RoutePlan
  → 断点续跑指纹（含 route_signature / 路由规则版本 / 引擎版本 / 预检版本）
  → process_page()
      ├─ native_pdf: extract_native_page → 原生 attempt → 质量评估
      │     ├─ accept/partial → 返回
      │     └─ escalate（仅质量 failure 且存在候选且预算允许）→ 进入 Provider 循环
      └─ Provider 循环（有界）
            调用 _call_provider（传输级重试，重试次数=settings.max_provider_retries）
            ├─ 结果无效（status≠success 或无 blocks）→ failure_type=invalid_result
            ├─ 传输/服务失败 → failure_type=transport_or_service（同 Provider 重试）
            └─ 结果有效 → 合并原生文本（若可用）→ 质量评估
                  ├─ accept → 返回
                  ├─ escalate 且存在候选且预算允许 → 记录 quality_below_bar 升级到下一个 Provider
                  └─ 否则返回（保留最佳成功结果，recommended_action 可为 review/partial）
  → normalize_page_relations()                   # Block.region_ids ↔ Page.regions
  → 写入 route_plan、quality_report、quality（兼容字段）
  → build_document_json + checkpoint（每页）
  → 最终 JSON Schema 校验 + verify_asset_consistency + 原子发布
```

## 4. 关键行为变化

1. **质量驱动升级**：初始路由仍是能力路由（`routing/policies.py` 保留 1.3.0 校准阈值逻辑），但 primary 的结果要经过 `quality/evaluator.py`。`recommended_action == "escalate"` 时才会调用 `RoutePlan.fallbacks` 中的下一个引擎。
2. **三类失败分开记录**：`failures.transport_or_service` / `failures.invalid_result` / `failures.quality_below_bar` 分别写入 `routing_trace.failure_types`；传输重试次数单独记为 `transport_retry_count`，不计入升级次数。
3. **有界调用**：`RoutePlan.max_attempts ≤ 2`（`MAX_PROVIDER_ATTEMPTS_PER_PAGE=2`，`MAX_ESCALATIONS_PER_PAGE=1`），已尝试路由不重复选择，不允许 A→B→A 循环；预算不足时即使存在候选也不会继续调用。
4. **原生文字保护**：`route == "native_pdf"` 且已有非空文本块时，warning 不会触发 OCR 升级（`native_text_preserved_warning_not_escalated` → `review`）；只有 hard failure（如表格/公式候选未恢复、坐标越界）才升级，并且升级后通过 `_merge_native_and_provider_blocks` 保留原生文本，路由记为 `mixed`。
5. **`quality_report` 与旧的 `quality` 并存**：`page.quality` 仍输出 V1.1 兼容字段，并补充 `quality_overall_status`、`recommended_action`、`quality_policy_version`；`document.quality_summary` 增加 `human_review_status`、`quality_policy_version`、`pages_by_recommended_action`、`pages_with_hard_failures`。
6. **阅读顺序**：`native_pdf.extract_native_page` 使用列感知排序（`quality/reading_order.py: detect_column_gutters` / `order_blocks_column_major`），不再只是按 bbox 的 Y 坐标排序；质量维度独立报告 `multi_column_reading_order_risk`。
7. **Benchmark 新模式**：`run_document(..., route_override=...)` 支持强制单引擎模式（禁止合并原生文本、禁止 fallback），供 Native Only / Paddle Only / MinerU Only / Smart Routing 四模式对照；默认 `None` 时行为与 V1.1 调用兼容。

## 5. 新增/变更文件清单

```text
schemas/document.v1.2.schema.json          新增 V1.2 Schema
examples/document.v1.2.sample.json         新增 V1.2 样例
src/pdf_recognition_engine/version.py      ENGINE/SCHEMA/MANIFEST → 1.2.0；SUPPORTED_SCHEMA_VERSIONS 增加 1.2.0
src/pdf_recognition_engine/validation.py   load_document_compatible；1.2.0 校验追加 semantic 校验
src/pdf_recognition_engine/models/         新增：document/page/region/block 语义校验与迁移
src/pdf_recognition_engine/quality/        新增：七维度质量评估与策略
src/pdf_recognition_engine/routing/        新增包（替代 routing.py）：policies/planner/executor
src/pdf_recognition_engine/orchestration/  新增：document_runner/page_processor
src/pdf_recognition_engine/output/         新增包（替代 output.py）：document/manifest/publisher
src/pdf_recognition_engine/benchmark_gt.py       新增
src/pdf_recognition_engine/benchmark_metrics.py  新增
src/pdf_recognition_engine/benchmark_v12_scoring.py  新增
src/pdf_recognition_engine/benchmark_v12.py      新增
src/pdf_recognition_engine/benchmark.py          CLI 增加 --v12 / --modes / --resume（原行为不变）
src/pdf_recognition_engine/engine.py             兼容门面
pyproject.toml                              wheel force-include 增加 document.v1.2.schema.json
docs/v1.2/*                                 本目录
benchmarks/ocr-test-set-v1.manifest.json    OCR_Test_Set_V1 四模式基准 manifest
```

## 6. 未改变的能力

- 输入范围（PDF / PNG / JPG / JPEG / TIFF / TIF / WEBP）；不引入文件分类、重命名、目录整理、复制、移动、删除。
- WebP / PDF 原始证据归档、SHA-256 校验、Provider payload 落盘与 `provider/index.json` 注册。
- `run_document()` 调用签名仅追加可选参数 `route_override=None`；旧调用方无需修改。
- 预检特征版本仍为 `1.3.0`；初始 `route_page` 路由逻辑与 1.3.0 文档一致。
- 传输层重试（`max_provider_retries`）、限速、并发限制、IP 允许网段校验。
- 断点续跑：指纹包含 `source_page_sha256`、预检版本、引擎版本、`route_signature`（含 fallbacks），路由变化会使旧缓存页失效并重算。
- 历史证据与既有测试结果文件未删除、未改写。
