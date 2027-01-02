# V1.2 独立验收报告

- 分支：`feat/v1.2-quality-routing`（基于 `main` 的 `52fc153040cc783add93e4e84dde5f6cbe6ab730`）
- 提交：`da2846215237d95de8b8629375cce74decad613d`（后续本报告的提交见 PR 时间线）
- PR：<https://github.com/jinking/pdf-recognition-engine/pull/3>（base `main`；未修改/合并 PR #2；未直接提交 `main`）
- CI：`verify-python-3.11` 通过（39s）、`verify-python-3.12` 通过（38s）
- 验收日期：2027-01-02
- 验收依据：任务书 + 实际代码/测试/真实 Provider 运行产物；本报告逐项区分"已完成 / 未完成 / 测试通过 / 测试失败 / 存在风险 / 需要人工决策"。

## 1. 最终交付物 12 项

| # | 交付物 | 状态 | 位置 / 说明 |
| --- | --- | --- | --- |
| 1 | V1.2 架构变更说明 | 已完成 | `docs/v1.2/01_ARCHITECTURE_CHANGES.md` |
| 2 | V1.2 JSON Schema | 已完成 | `schemas/document.v1.2.schema.json`（`schema_version=1.2.0`），打包进 wheel，`examples/document.v1.2.sample.json` 通过校验 |
| 3 | V1.1→V1.2 兼容策略 | 已完成 | `docs/v1.2/02_SCHEMA_AND_COMPATIBILITY.md`；`load_document_compatible` / `migrate_document_to_v12` 无损迁移 + 幂等，V1.0/V1.1 继续读取 |
| 4 | Quality Evaluator 实现 | 已完成 | `src/pdf_recognition_engine/quality/`（evaluator/models/policy + 7 维度模块），`docs/v1.2/03_QUALITY_EVALUATOR.md` |
| 5 | RoutePlan 实现 | 已完成 | `src/pdf_recognition_engine/routing/`（planner/policies/executor），`docs/v1.2/04_SMART_ROUTING_AND_ESCALATION.md` |
| 6 | 质量驱动升级实现 | 已完成（策略阈值未在开发集重标定，见风险） | `routing/executor.py` + `orchestration/page_processor.py`；三类失败分离、升级有界、原生文字保护；真实基准有 15 次升级证据 |
| 7 | Benchmark 升级实现 | 已完成 | `benchmark_gt.py`、`benchmark_metrics.py`、`benchmark_v12_scoring.py`、`benchmark_v12.py`、`benchmark.py --v12`；`docs/v1.2/05_BENCHMARK.md` |
| 8 | 测试报告 | 已完成 | `docs/v1.2/06_TEST_REPORT.md`（Ruff 全通过；全量 pytest 3.11/3.12 均 **216 passed, 10 skipped**；CLI validate；wheel 构建；跳过原因说明） |
| 9 | Provider 对比报告 | 已完成 | `docs/v1.2/07_PROVIDER_COMPARISON_REPORT.md` + `benchmark-results/ocr-test-set-v1-v12/provider-comparison.json` |
| 10 | 智能路由评估报告 | 已完成 | `docs/v1.2/08_SMART_ROUTING_EVALUATION_REPORT.md` + `routing-analysis.json` |
| 11 | 性能与成本报告 | 已完成（金额成本不可得，见"未完成/风险"） | `docs/v1.2/09_PERFORMANCE_AND_COST_REPORT.md` |
| 12 | Git Commit 和 PR 链接 | 已完成 | commit `da28462`；PR <https://github.com/jinking/pdf-recognition-engine/pull/3>（CI 3.11/3.12 通过） |

基准产物目录：`benchmark-results/ocr-test-set-v1-v12/`（`report.json`、`report.md`、`provider-comparison.json`、`routing-analysis.json`、`finalize-log.json`、`sample-results/<OCR-001..010>/<mode>.json`）。`runs/`（230MB，含 Provider 原始证据）与 `OCR_Test_Set_V1` 数据集按 `.gitignore` 不入库，仅本地保留。

## 2. 任务书阶段验收（Phase 1–5）

| 阶段 | 状态 | 证据 |
| --- | --- | --- |
| Phase 1 数据模型 | 已完成 | `models/document.py|page.py|region.py|block.py`；V1.2 Schema 元校验 + 语义校验 + V1.0/V1.1→V1.2 迁移；`tests/unit/test_v12_schema.py` 15 passed |
| Phase 2 质量评估 | 已完成 | 七维度独立状态（`pass/warning/fail/not_applicable`），硬失败不被综合分掩盖；`decide_action` 五分支；内容识别质量恒 `not_measured` 且不把 Provider confidence 当准确率；`test_quality_evaluator.py` 17 passed |
| Phase 3 路由升级 | 已完成（质量效果见下） | 传输失败同 Provider 重试、无效结果切换、质量不达标升级、禁止循环/无限调用、保留全部历史尝试；`test_v12_routing.py` 9 passed；真实运行证据：队列满 400 重试、`submission_ambiguous`、`provider_partial_result`、15 次质量升级 |
| Phase 4 Benchmark | 已完成 | 四模式同输入统一评测；七组指标独立；缺 GT 标 `not_available` 不补造；真实运行并生成四类报告 + 逐样本结果；`test_v12_benchmark.py` 10 passed |
| Phase 5 Engine 拆分 | 已完成 | `engine.py` 兼容门面；`orchestration/`、`output/`、`routing/`、`quality/` 包；`run_document()` 公共接口兼容；断点续跑/原子发布/资产一致性校验保留并通过全量回归 |

## 3. 验收门槛逐项对照

### 3.1 P0 工程门槛

| 门槛 | 状态 | 证据/说明 |
| --- | --- | --- |
| Schema 100% 通过 | 测试通过 | 引擎产出（离线 fixture、真实 Provider 运行）经 `validate_document` / V1.2 Schema 校验；3 个示例 CLI validate 通过 |
| 页面覆盖率 100%、不静默丢页 | 测试通过 | 真实基准 31 页全部有记录：`native_only` 1 completed/9 partial、`paddle_only` 9/1/0、`mineru_only` 9/0/1（OCR-009 失败页保留原因）、`smart_routing` 10/0/0 |
| 资产一致性 100% | 测试通过 | `verify_asset_consistency` 在发布前强制校验；真实文档全部通过；`test_evidence_archive.py`/`test_data_integrity.py` 通过 |
| Region 引用有效率 100% | 测试通过 | 语义校验拒绝未知引用、重复 ID、页号不一致、缺来源资产、缺显式坐标系统；真实运行暴露的无几何 Region 已按显式 `unknown/not_applicable` 修复并通过校验 |
| 所有 Provider 调用有记录 | 测试通过 | 每次调用落 `processing_attempts`（含耗时、状态、错误码、failure_type、response_sha256、raw payload 资产引用）；真实基准 31 页均有 attempts 证据 |
| 所有失败有明确原因 | 测试通过 | 失败页保留 `status=failed` + attempt `error_code`/`failure_type` + `quality_report.hard_failures`；如 OCR-009 mineru `provider_partial_result`、OCR-002 paddle 第 6 页 `submission_ambiguous` |
| 无来源识别结果 | 测试通过 | 每个 Region 必填 provider/source_asset_id（或 provider_payload_asset_id）；真实文档均通过语义校验 |

### 3.2 P0 功能门槛

| 门槛 | 状态 | 证据 |
| --- | --- | --- |
| 质量不达标触发升级 | 测试通过 + 真实运行验证 | 单测 `test_quality_failure_after_successful_primary_escalates_once`；真实 `smart_routing` 15 次 `quality_below_bar` 升级 |
| 传输重试与引擎升级独立 | 测试通过 | `transport_retry_count` 与 `escalation_count` 分离；真实证据：Paddle HTTP 400 code 10010 → `provider_queue_full` 可重试；`submission_ambiguous` 计 transport 失败不自动重提 |
| 质量决策可解释 | 测试通过 | `QualityReport.decision_reasons`、`hard_failures`、`warnings`、`recommended_action` 写入文档；`routing_trace` 记录每次升级链 |
| 路由可复现 | 测试通过 | `ROUTING_RULES_VERSION=1.4.0`、`QUALITY_POLICY_VERSION=1.0.0`、`benchmark_policy_version=1.0.0` 随报告记录；`RoutePlan.as_dict()` 落盘到页 |
| 预算约束 | 测试通过 | `MAX_PROVIDER_ATTEMPTS_PER_PAGE=2`、`MAX_ESCALATIONS_PER_PAGE=1`；真实运行每页 ≤2 次 Provider 调用 |
| 人工复核状态保留 | 测试通过 | `needs_review` / `recommended_action` / `quality_summary.human_review_status="pending"`；修复了已 `accept` 页面仍被误标复核的不一致 |

### 3.3 P0 识别质量门槛

| 门槛 | 状态 | 说明 |
| --- | --- | --- |
| 用固定 GT 输出真实指标 | 已完成 | 10 样本 / 31 页真实运行；七组指标独立输出；缺 GT 的指标 `not_available`（OCR-001 全不可用；OCR-003 文本无参考；OCR-004 仅 5 条公式有 LaTeX 等） |
| 完成四模式对照后再定准入线 | 已完成对照，未定准入线 | 最终数据：文本 CER native 0.6855 / paddle 0.7053 / mineru 0.3451 / smart 0.6391；表格单元格 0/0/0.5351/0.3596；阅读顺序 pairwise 0.7634/0.6876/1.0/0.7696；数值字段 0.5849/0.7807/0.3003/0.4073 |
| 无 GT 不得宣传为提升 | 已遵守 | OCR-001 未计算任何质量指标；报告不宣称识别质量提升 |
| 不预设统一准确率，不把 confidence 当准确率 | 已遵守 | 无统一分数；内容识别质量恒 `not_measured`，文档与测试均有声明 |
| **smart_routing 是否优于最佳单引擎** | **未达成（如实记录）** | 5 项能力全部 `improved_over_best_single_engine=false`；根因：15 次升级中 12 次为 `mineru_vlm→Paddle`，把文本更好的 MinerU 输出替换为更差的 Paddle 输出 |

### 3.4 工程回归

| 检查 | 结果 |
| --- | --- |
| Ruff | **通过**（`ruff check src tests`：All checks passed） |
| 全量 pytest | **216 passed, 10 skipped**（3.11 与 3.12 一致；最终一次运行 3.12 49.69s / 3.11 31.30s） |
| Provider Fixture 回放 | **通过**（`test_provider_fixtures.py` 7 passed，含于全量） |
| Integration | **通过**（`tests/integration` 1 passed） |
| Schema 校验 | **通过**（示例与真实输出全部通过；`test_v12_schema.py` 15 passed） |
| Build / wheel | **通过**（`python -m build --wheel` 成功，wheel 含全部新模块与三份 Schema） |
| V1.1 历史样本回归 | **通过**（`test_engine_v11_pipeline.py` 执行用例通过；5 个依赖外部 P0 审计证据的用例保持跳过，未放宽/删除） |
| V1.2 新功能专项 | **通过**（51 个专项用例，含本轮新增的 4 个缺陷回归测试） |
| CI | `verify-python-3.11` pass、`verify-python-3.12` pass |

**测试失败项**：无（本地与 CI 全通过）。

## 4. 本分支发现并修复的问题（均有回归测试与真实运行证据）

1. **PaddleOCR 共享队列满 HTTP 400（业务码 10010）被当作不可重试 4xx**：`providers/paddle.py` 增加业务码识别 → `provider_queue_full` 可重试传输错误；真实重跑 `OCR-002 paddle_only` 从 12 页全失败变为 11/12 页完成（第 6 页 `submission_ambiguous` 主动停止重提）。
2. **无坐标 Paddle markdown 图片 Region 导致 V1.2 校验失败（`smart_routing` OCR-002/010 ValueError）**：`models/region.py: normalize_region` 显式标记 `coordinate_system="unknown"`、`alignment_status="not_applicable"`（不伪造坐标）；重跑后 OCR-002/010 `smart_routing` 均 completed。
3. **OmniDocBench 单页无 `page_number` 的 GT 被误判无参考**：`benchmark_gt._reference_pages` 按第 1 页加载，05/06/09 恢复可评分。
4. **已 `accept` 页面因升级前遗留 warning 仍标 `needs_review`**：`document_runner.py` 用最终 `quality_report.recommended_action` 统一决定；真实重跑 OCR-008 `smart_routing` 验证该页 `needs_review=false`。
5. **`.gitignore` 中 `output/` 会误忽略新 `src/pdf_recognition_engine/output/` 包**：收窄为 `/output/`；否则 V1.2 包不会入库（已用 `git check-ignore` 验证）。

## 5. 未完成 / 未达标事项

| 事项 | 状态 | 原因 / 影响 |
| --- | --- | --- |
| smart_routing 优于单引擎 | **未达成** | 上述 12 次 `mineru_vlm→Paddle` 升级导致 5 项能力全部劣于最佳单引擎；路由阈值与升级策略需在开发集上重新校准，不能在当前版本宣传提升 |
| 真实 API 金额成本 | **不可得** | PaddleOCR/MinerU 响应不含金额字段 → `api_cost=null`、`cost_known=false`；仅能报告调用次数（38 vs 31） |
| 公式识别质量对比 | **不可判定** | 17 条带 LaTeX 的 GT 公式，各模式 `formulas_matched=0`（无预测公式块与 GT 框 IoU≥0.5 匹配且预测无 LaTeX payload），精确匹配率全 0；指标虽 `measured`，但不构成能力排序 |
| OCR-001 质量指标 | **不可计算** | GT 无任何参考答案（`unavailable`），未补造；仅性能/运行状态可观测 |
| OCR-003 文本、OCR-004 第 1 页公式、OCR-010 第 2 页 | **部分不可计算** | GT `partial`：OCR-003 文本 null；OCR-004 第 1 页 86 条公式无 LaTeX；OCR-010 第 2 页 `unavailable` |
| 10 个既有跳过测试 | **保持跳过** | 依赖本分支不携带的 P0 审计证据目录；未修改为通过、未删除 |
| 受控性能基准 | **未完成** | 本机运行期间负载 30–45 且发生系统睡眠，墙钟时间不能作为 SLA；需在空闲机器上按固定条件复测 |

## 6. 存在风险

1. **升级策略"降级替换"风险（高）**：当前在 MinerU hard failure 时回退到 Paddle，会把更差文本替换掉更好文本；真实数据已证明会拉低 CER（0.3451→0.6391）。
2. **原生页 warning 面过宽（中）**：OCR-002 的 12/12 原生页全部进复核，其中多数是 `reading_order: Preflight detected a multi-column layout but column-major reading order could not be verified` 这类通用告警。
3. **公式能力未被有效评测（中）**：预测公式块无 LaTeX payload 且 bbox 匹配为 0，公式维度的算法/适配器需专项排查后再评估。
4. **成本口径缺失（中）**：无金额字段就无法验证"智能路由节省成本"，只能验证调用次数。
5. **样本量小（中）**：10 样本 / 31 页，且多数 GT 为 `source_verified` 官方标注而非人工逐字核验；单指标差异不可外推。
6. **Benchmark 产物入库策略（低）**：只入库 `report.*`、`provider-comparison.json`、`routing-analysis.json`、`finalize-log.json`、`sample-results/`；`runs/`（230MB 含 Provider 原始响应/zip）与数据集留本地，复现需重新运行真实 Provider。
7. **CI 环境与本地差异（低）**：CI 3.11/3.12 均通过；但 CI 无真实 Provider 凭证，真实 Provider 行为仅在本地验证。

## 7. 需要人工决策的事项

1. **是否接受当前路由/升级策略进入 main**：代码与门禁工程上完整，但质量指标未超过 MinerU-only；建议要么按本报告 §8 建议先改升级策略再合，要么合并为"V1.2 基础能力"但明确不宣称质量提升。
2. **升级策略调整方案（需确认后再改代码）**：当主引擎仅因表格/公式候选未恢复而 hard failure、且候选引擎不具备对应恢复能力时，是否改为"保留主引擎输出 + 标记 review"而非"替换为候选引擎输出"；是否调宽原生页 warning 触发阈值。
3. **成本数据来源**：是否接入供应商账单/用量接口或人工回填，以便 `api_cost/cost_known` 可验收。
4. **Ground Truth 补全**：是否安排人工转写 OCR-001、补 OCR-003 文本 HTML、OCR-004 第 1 页公式 LaTeX、OCR-010 第 2 页标注，以便这些样本进入质量对比。
5. **P0 审计证据**：10 个跳过用例依赖的审计证据是否应纳入仓库或 CI artifact，由项目负责人决定。
6. **PR #3 处理**：是否合并、是否先补充上述策略调整；PR #2 仍独立，未被本分支修改或合并。

## 8. 结论

- **工程交付**：任务书的 12 项交付物齐备，P0 数据模型/质量评估/路由/Benchmark 与 P1 拆分均已落地；本地与 CI 测试全部通过（216 passed, 10 skipped 为既有环境跳过）。
- **识别质量**：按任务书"用固定 Ground Truth 输出真实指标、不预设统一准确率、无 GT 不宣传提升"的要求，本报告只陈述实测：在 `OCR_Test_Set_V1` 上 MinerU VLM 单引擎在文本/表格/阅读顺序领先，PaddleOCR 在数值字段领先，**smart_routing 当前未超过最佳单引擎**，且公式与成本两项受数据/接口限制无法下结论。
- **建议**：本 PR 可作为 V1.2 架构与评测基线；是否在调整升级策略（避免 MinerU→Paddle 降级替换）后再作为生产默认路由，请金总决策。
