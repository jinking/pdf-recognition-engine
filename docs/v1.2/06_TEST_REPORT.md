# V1.2 测试报告

版本：`1.2.0`（`feat/v1.2-quality-routing`，基线 `52fc153040cc783add93e4e84dde5f6cbe6ab730`）
执行日期：2027-01-02
执行环境：macOS 26.5.2（Darwin）；Python 3.12.13（主 venv）与独立 Python 3.11.15 venv（`/tmp/pr-v12-venv311`，`uv venv` + `uv pip install -e ".[dev]"`）；pytest 9.2.0；ruff 0.17.8。

## 1. 结果总览

| 检查项 | 命令 | 结果 |
| --- | --- | --- |
| Ruff（静态检查） | `python -m ruff check src tests` | **All checks passed!**（3.12 与 3.11 均通过） |
| 全量 pytest（Python 3.12） | `PYTHONPATH=/tmp/pr-v12/src python -m pytest -q` | **216 passed, 10 skipped**（最终 49.69s） |
| 全量 pytest（Python 3.11） | 同上（3.11 venv） | **216 passed, 10 skipped**（最终 31.30s） |
| Provider Fixture 回放 | `pytest tests/unit/test_provider_fixtures.py` | **7 passed**（含于全量） |
| Integration 离线端到端 | `pytest tests/integration` | **1 passed**（含于全量） |
| 证据/数据完整性（SHA-256 所属模块） | `pytest tests/unit/test_evidence_archive.py tests/unit/test_data_integrity.py` | **13 passed**（含于定向 31 passed） |
| V1.1 Schema/版本契约回归 | `pytest tests/unit/test_v11_schema.py tests/unit/test_version_contract.py` | **10 passed** |
| 定向回归集（Fixture+Integration+证据+Schema+版本） | `pytest tests/unit/test_provider_fixtures.py tests/integration tests/unit/test_evidence_archive.py tests/unit/test_data_integrity.py tests/unit/test_v11_schema.py tests/unit/test_version_contract.py` | **31 passed, 5 warnings**（4.97s） |
| V1.2 新增专项测试 | `tests/unit/test_quality_evaluator.py` + `test_v12_schema.py` + `test_v12_routing.py` + `test_v12_benchmark.py` | **51 passed**（17+15+9+10） |
| CLI Schema 校验 | `python -m pdf_recognition_engine.cli validate examples/*.json` | 3 个样例全部 `{"valid": true}` |
| Wheel 构建 | `python -m build --wheel --outdir /tmp/pr-v12-dist`（3.11） | 成功产出 `pdf_recognition_engine-1.2.0-py3-none-any.whl`，已核对包含全部新模块与三份 Schema |
| 真实 Provider 冒烟/基准 | `benchmark --v12`（见 07/08 报告） | 真实调用成功并落盘（无 mock 冒充）；详见 `07_BENCHMARK_RESULTS.md` |

跳过的 10 个测试均为仓库既有行为，原因一致：`P0 audit evidence is not present in this checkout`（`test_engine_v11_pipeline.py` 5 个、`test_real_provider_outputs.py` 5 个）。这些用例依赖本分支不携带的历史 P0 审计证据目录，**不是**V1.2 新增或放宽的跳过；`test_engine_v11_pipeline.py` 剩余 1 个用例（`test_v10_document_reading_compatibility_remains`）与全部 V1.2 新测试均已执行通过。

## 2. Ruff

- 命令：`PYTHONPATH=/tmp/pr-v12/src /Users/huangjinjin/Documents/ChatGPT/PDF-Recognition-Engine/.venv/bin/python -m ruff check src tests`
- 结果：`All checks passed!`
- 说明：本轮在新增/重命名模块后执行 `ruff check --fix` 修正导入排序与未使用导入，随后手工修正 `engine.py` 兼容门面的再导出写法（`adapter_versions as _adapter_versions`），最终无告警、无 `# noqa` 规避。

## 3. 全量回归

两个 Python 版本结果一致：**216 passed, 10 skipped**。主要变化（相对 V1.1 基线）：

- 新增 51 个 V1.2 专项测试（质量评估 17、数据模型/Schema 15、路由与升级 9、Benchmark 10）。
- 修改 `tests/unit/test_engine_v11_pipeline.py`、`tests/integration/test_end_to_end_offline.py`、`tests/unit/test_version_contract.py` 适配 V1.2 版本轴与 Schema 版本（`1.2.0`）以及页级 `regions` 规范输出；断言仍校验 V1.1 能力不回退（原生解析、Provider 原始响应归档、SHA-256 校验）。
- `benchmark_cli` 相关的既有测试保持通过（`test_v12_benchmark.py` 内含四模式报告与 CLI 测试）。

告警仅 5 条第三方 SWIG 弃用告警（PyMuPDF 引入的 `SwigPyPacked/SwigPyObject/swigvarlink` `DeprecationWarning`），与 V1.2 代码无关。

## 4. V1.2 专项测试覆盖

### 4.1 质量评估（`tests/unit/test_quality_evaluator.py`，17 passed）

- `test_clean_page_passes_all_applicable_dimensions`：干净页面各适用维度 `pass`。
- `test_quality_report_validates_against_v12_schema`：`QualityReport` 通过 V1.2 JSON Schema。
- `test_dimensions_are_independent_and_failures_are_not_masked`：单维失败不会被平均分掩盖。
- `test_text_dimension_flags_missing_replacement_and_control_text`：无文本/替换符/控制字符。
- `test_structure_dimension_detects_invalid_and_duplicate_blocks`。
- `test_table_dimension_validates_recovery_payload_and_cell_bounds`：表格候选未恢复与单元格越界。
- `test_formula_dimension_detects_unrecovered_and_unrecognized_formulas`。
- `test_reading_order_detects_columns_and_column_major_violations` 与 `test_order_blocks_column_major_reads_columns_and_full_width_bands`：双栏/通栏阅读顺序。
- `test_coordinate_dimension_reports_bounds_and_non_finite_values`：超界/非有限坐标。
- `test_asset_dimension_checks_region_blocks_and_provider_payloads`：Region/Block 来源资产与原始响应引用。
- `test_policy_decides_accept_escalate_partial_and_review`：`recommended_action` 五个分支。
- `test_evaluator_escalates_failure_when_fallback_is_available`。
- `test_provider_confidence_is_never_reported_as_recognition_accuracy`：内容识别质量恒为 `not_measured`，Provider confidence 不作为准确率。
- `test_skipped_page_marks_dimensions_not_applicable`。
- `test_engine_attaches_quality_report_to_processed_pages`：引擎集成；断言 `quality.needs_review == (recommended_action != "accept")`，防止已 `accept` 的页面因遗留 warning 被误标复核。
- `test_warning_escalates_for_ocr_pages_but_not_over_preserved_native_text`：原生文字保护。

### 4.2 数据模型与 Schema（`tests/unit/test_v12_schema.py`，15 passed）

覆盖：V1.2 Schema 元校验与必需关系；示例与迁移文档校验；V1.0/V1.1→V1.2 无损迁移（含内嵌 Region 内容保留、幂等、冲突拒绝）；Schema 拒绝缺失 `page.regions`/`block.region_ids`；语义校验拒绝重复 `region_id`、未知引用、页号不一致、缺失资产引用、缺显式坐标系统/Provider 载荷、遗留内嵌不一致；引擎 V1.2 输出使用规范关系与 Region 引用；`normalize_page_relations` 不重复嵌入；`load_document_compatible` 读取 V1.1 并迁移；`test_geometry_less_region_is_explicitly_unknown_and_valid`（本轮新增，覆盖无几何 Region 显式 `unknown` / `not_applicable` 且通过校验）。

### 4.3 路由与升级（`tests/unit/test_v12_routing.py`，9 passed）

覆盖：`RoutePlan` 字段与 Schema 校验；升级候选预算/循环禁止；传输失败同 Provider 重试后成功；传输重试耗尽后仅升级一次；无效结果升级且保留全部尝试；主引擎成功后质量不达标升级一次；引擎循环禁止与尝试次数有界；原生文字不被覆盖；`test_paddle_queue_full_http_400_is_retryable_transport_failure`（本轮新增，覆盖 HTTP 400+业务码 10010 映射为可重试传输失败并通过 `classify_provider_exception` 分类，其它 400 仍为不可重试）。

### 4.4 Benchmark（`tests/unit/test_v12_benchmark.py`，10 passed）

覆盖：CER/WER 精确可追溯；数字字段抽取（日期/金额/编号）；表格 HTML span 展开与单元格比对；公式归一化/顺序/IoU；GT 加载器对 unavailable/缺失标注的标记；`test_ground_truth_loader_accepts_single_page_dict_without_page_number`（本轮新增，覆盖 OmniDocBench 单页无 `page_number` 对象按第 1 页加载）；`score_sample` 七组指标；unavailable GT 永不评分；四模式报告生成与缺 GT 处理；`test_v12_cli_runs_selected_modes_and_rejects_unknown_modes`（本轮新增，覆盖 `--modes` 选择与未知模式拒绝）。

## 5. 本分支发现并修复的真实缺陷（均有回归测试）

| 缺陷 | 发现场景 | 修复 | 回归测试 |
| --- | --- | --- | --- |
| PaddleOCR AI Studio 共享队列满时返回 HTTP 400 `{"code":10010,"msg":"任务提交队列已满，请稍后重试"}`，原实现当作不可重试的 `http_400` | 真实 Benchmark `paddle_only` 多次整页失败后定位 | `providers/paddle.py` 在通用 4xx 分支前识别业务码 10010 → `ProviderError(code="provider_queue_full", retryable=True)`，走同 Provider 传输重试；其它 4xx（如 20001）仍为不可重试 | `test_paddle_queue_full_http_400_is_retryable_transport_failure` |
| PaddleOCR markdown 图片引用 Region 没有任何坐标（`bbox=null`、`provider_bbox=null`），V1.2 语义校验拒绝导致整份文档 `ValueError` | 真实 Benchmark `smart_routing OCR-002` | `models/region.py: normalize_region` 在几何全缺失时显式写 `coordinate_system="unknown"`、`alignment_status` 由 `unverified` 降为 `not_applicable`（不伪造坐标；Schema 允许顶层 `unknown`） | `test_geometry_less_region_is_explicitly_unknown_and_valid` |
| GT 加载器漏掉 OmniDocBench 单页 dict（无 `page_number` 键）导致 05/06/09 被标为 `unavailable` | 真实 Benchmark GT 审计 | `benchmark_gt.py: _reference_pages` 将含 `text_blocks`/`tables`/`formulas` 的单页 dict 视为第 1 页 | `test_ground_truth_loader_accepts_single_page_dict_without_page_number` |
| 页面经升级后最终 `quality_report.recommended_action="accept"`，但遗留 `quality.needs_review=true`（来自升级前 PaddleOCR 草稿 warning），导致 `quality_summary.pages_needing_review` 与推荐动作不一致 | 真实 Benchmark OCR-008 `smart_routing` 第 1 页（124 页中仅此 1 例；页面已由 `paddle_structure` 升级到 `mineru_vlm` 并通过质量评估） | `orchestration/document_runner.py` 以 `quality_report.recommended_action != "accept"` 统一决定 `quality.needs_review`；修复后用最终代码真实重跑 OCR-008 `smart_routing`，该页 `needs_review=false`、样本复核页数 1→0 | `test_engine_attaches_quality_report_to_processed_pages`（断言扩展） |

## 6. 未在本次自动化中覆盖、需要在真实环境确认的项目

- **真实 Provider 成本字段**：PaddleOCR AI Studio 与 MinerU 当前返回中不含计费金额，报告如实输出 `api_cost: null`、`cost_known: false`；未以估算值替代。需要供应商账单接口或人工回填后，成本结论才能从"不可得"变为"实测"。
- **真实 Provider 墙钟时间**：本机运行 Benchmark 时系统负载极高（load average 峰值 30–45），且出现系统睡眠，单页墙钟耗时可能从数十秒被拉长到数十分钟。该时间记录为真实 wall clock，不代表引擎在正常负载下的性能；需要独立、空闲机器复测才能作为 SLA 依据。
- **GT 覆盖缺口**：OCR-001 无可核验 GT；OCR-003 表格无 HTML；OCR-004 第 1 页公式无 LaTeX；OCR-010 第 2 页标注 `unavailable`。这些页面/指标在报告中保持 `not_available`，不做补造。
- **跳过用例所依赖的 P0 审计证据**：本分支不携带该证据目录，10 个跳过用例保持原状，未修改为通过或删除。
