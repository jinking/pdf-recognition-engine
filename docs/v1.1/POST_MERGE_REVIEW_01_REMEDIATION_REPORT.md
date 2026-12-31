# PDF Recognition Engine｜合并后独立 Review 整改报告

- 任务编号：`POST-MERGE-REVIEW-01`
- 仓库：`https://github.com/jinking/pdf-recognition-engine`（PUBLIC）
- 基线：`aa0339313d31dede5c53b28043b6e2ba7cd7fc47`
- 上一轮整改 Commit：`818ae5205d9de492d4379f318022963dd6895c8f`（分支 `remediation/p1.6-p1.8`，PR #1 已合并）
- 合并 Commit：`7fba80ccf42d3f5754525e0035e60907ed36716a`（`main` 基线）
- 本轮整改分支：`remediation/post-merge-review-20261231`
- 本轮代码 Commit：`bca3e61c1397cc01a740207e39c941c3ef21a0df`、`b5eeb5a`（文档）、`9e5e5e6`（复查缺口修复，sanitiser 3.0.0；后续文档提交见分支 `git log`）
- 本轮 PR：#2（https://github.com/jinking/pdf-recognition-engine/pull/2），未合并 `main`

## 0. 执行边界与工作区状态

- 分支从最新 `main`（`7fba80c`，包含 PR #1 合并提交）创建；未覆盖其他提交。
- 未执行 `git reset --hard`、未丢弃用户未提交修改、未重写 `main` 历史、未强制推送。
- 工作区原有用户未提交修改（`README.md`、`src/pdf_recognition_engine/benchmark.py`、`src/pdf_recognition_engine/benchmark_scoring.py` 等）保持原状，**不在本轮 PR 中**。本轮 PR 只包含本任务的源码、Fixture、测试和文档修改。

## 1. 问题与整改总表

| 编号 | 问题 | 原因 | 修改文件 | 新增测试 | 实际结果 |
|---|---|---|---|---|---|
| P0-01 | 公开 Fixture 泄漏真实文档内容与签名 URL | MinerU `*_model.json` 直接复制原始文件；Paddle Fixture 保留真实签名 URL/图片字段；MinerU `content_list_v2` 残留下页脚文本 | `tests/fixtures/providers/build_fixtures.py`、`fixtures.json`、三个 Fixture 文件、`PROVENANCE.md` | `test_provider_fixtures.py` 安全/确定性测试（初版 17 项，复查补齐后 22 项） | 通过：递归白名单 sanitiser 3.0.0 重建，原审计包对照无原始串残留；22 passed；SHA-256 与 Manifest 匹配；两次重建 byte-identical；历史风险已记录并备份 Bundle（详见 §3） |
| P0-02 | 复查发现四类默认放行缺口：未知 JSON 键/未知字段数字/ZIP 未知成员名/ZIP 扫描器跳过未知后缀 | 键名、数值与成员名校验非白名单；扫描器只遍历已知后缀 | `tests/fixtures/providers/build_fixtures.py`、`PROVENANCE.md`、`fixtures.json`、`tests/unit/test_provider_fixtures.py` | 新增 5 项对抗测试（未知键、未知数值、非规范成员名与路径逃逸、ZIP 未知后缀载荷、ZIP 路径逃逸） | 通过：未知键→`redacted_key_NNN`、未知字段数字→`0`、非规范成员名→`member-<sha12>`、路径逃逸直接拒绝、ZIP 扫描全部成员且未知后缀非空即失败；真实 Fixture 字节与 SHA-256 不变 |
| P1-01 | 页面几何 DPI 计算公式错误 | `pixel_width / expected * 72` 将已由页面尺寸与 DPI 推导出的预期像素再次缩放；且 `verify_page_geometry` 未被生产链路调用 | `regions/coords.py`、`engine.py`、`adapters/paddle_v2.py`、`adapters/mineru_v4.py` | `test_geometry_relative_error_uses_actual_vs_expected_pixel_formula`、`test_real_pdf_rotations_and_dpis_assert_exact_pdf_point_values` 等 | 通过：改用 `abs(pixel - expected) / expected`，阈值 0.02；`assess_page_geometry` 缺失尺寸/旋转非法/DPI 缺失/尺寸不匹配均判不可信；`engine.py` 统一调用 `verify_page_geometry` 并写入 `processing.pages[].page_geometry` 与页面 `page_geometry` |
| P1-02 | 旋转页面坐标与坐标帧不完整 | 旋转后可见宽高交换未在几何校验中区分；内部像素 bbox 与源页/OCR 输入/provider 帧混用；不可信几何仍可能产生 verified 坐标 | `regions/coords.py`、`regions/__init__.py`、`adapters/paddle_v2.py`、`adapters/mineru_v4.py`、`engine.py` | `test_coordinate_trust.py` 扩充至 45 项：0/90/180/270 × DPI 72/144/200/300（16 组合）、CropBox、非标准尺寸、OCR 输入缩放、尺寸不匹配、页面尺寸缺失、越界/反向/零面积、生产管线 | 通过：16 组真实 PDF 断言精确 PDF Point 值；CropBox 90° 断言 `[20,210,50,270]`；缩放 OCR 输入断言 `[20,180,50,240]` 并记录 `coordinate_transform`；不可信几何下 `alignment_status=unverified`、block `bbox=null`、原始 `provider_bbox` 保留且不裁剪；内部 MinerU 像素帧改为 `provider_rendered_page` |
| P1-03 | 原始文件已写但 Index 缺失，重试 reused 跳过 Index 更新 | `archive_provider_payload` 仅在新建文件时更新 Index；损坏 Index 被静默当空或覆盖 | `evidence.py` | `test_scenario_a_existing_file_without_index_is_reindexed_on_archive`、`test_scenario_b_wrong_index_sha_is_detected_and_repaired`、`test_scenario_c_corrupt_index_is_recovered_with_a_recorded_event`、`test_scenario_c_unrecoverable_corrupt_index_fails_explicitly`、`test_corrupt_index_is_never_silently_overwritten_by_archive` | 通过：新建与重用都保证 Index 记录存在且匹配；损坏 Index 可恢复时记录 `recovery` 事件，不可恢复时明确失败；archive 遇到损坏 Index 抛出 `ProviderEvidenceError` 而不静默覆盖 |
| P1-04 | 资产一致性只有单向检查，缺少元数据、重复、路径逃逸与符号链接检查 | 仅校验 `Provider Index -> Document Assets` 的部分字段与文件存在性 | `evidence.py` | 场景 D/E 测试、`test_duplicate_index_entries_and_duplicate_asset_ids_are_detected`、`test_index_and_document_asset_field_mismatches_are_detected`、`test_asset_and_index_path_escapes_are_detected`、`test_symlink_escape_is_detected`、`test_unregistered_provider_file_on_disk_is_detected` | 通过：双向核对 asset_id/path/sha256/bytes/provider/page_number/api_version/type/kind/model/task_type；检测重复 Index Entry、重复 Asset ID、字段缺失/不匹配、丢失/篡改文件、Index 缺失或损坏、路径逃逸、符号链接逃逸、磁盘孤儿文件 |
| P1-05 | MinerU 下载 ZIP 后失败路径未关联原始证据 | ZIP 归档后的完整性/成员/图片/JSON/Adapter/结果转换异常有些直接抛出，未附加 `raw_payload_*` | `providers/mineru.py`、`engine.py` | `test_data_integrity.py` 新增 6 个真实失败路径测试（invalid zip、ZIP 成员限制、图片提取 OSError、深层嵌套 JSON/`RecursionError`、成员 CRC 读取失败、结构化结果转换异常） | 通过：6 条路径均保留 `raw_payload_asset_id/sha256/bytes`、归档文件与 Index 一致；失败信息不含 API Token/Authorization；engine 的失败 Attempt 记录 raw 三元组 |
| P1-06 | 校验失败仍可能留下 completed 正式产物 | 每页处理直接写正式 `output/doc_*/document.json`；最终 Schema/Asset 校验后置；无 staging 与发布状态 | `engine.py`、`output.py` | `test_successful_publish_marks_manifest_published_and_removes_staging`、Schema 失败注入（新产物/已有产物）、Asset 失败注入、Manifest 失败+续跑、发布中断（swap 前/后）共 7 项 | 通过：staging 独立保存 `checkpoint.document.json`（`artifact_state=processing`）；最终候选通过 Schema → Asset 双向一致性 → Manifest 校验后才原子发布；Manifest 区分 `processing`/`validated`/`published`；失败不产生新正式 `document.json`，旧有效产物字节不变；中断后可从 staging/checkpoint 恢复续跑 |
| P2-01 | 整改报告与 GitHub 实际状态不一致 | 旧报告含本地绝对路径、错误仓库地址、未合并/未触发 CI 的过期表述 | `docs/v1.1/P1.6_P1.8_REMEDIATION_REPORT.md`、本报告 | 文档核对 | 通过：删除本地绝对路径；更新 PR #1 已合并、合并 Commit、Actions 实际运行；区分本地与 CI；保留全部 NOT_VERIFIED，未将任何 NOT_VERIFIED 改为通过 |

## 2. 关键实现说明

### 2.1 P0 Fixture 脱敏

- `tests/fixtures/providers/build_fixtures.py`（`sanitizer_version=3.0.0`）为**递归默认拒绝**：遍历字典/列表/字符串任意层级，按字段角色替换 OCR 文本、公式、表格 HTML 文本节点、Markdown、文档名、UUID、图片路径、签名 URL 与 log id；**键名与数值同样白名单**——仅 `_KNOWN_KEYS` 中的结构键原样保留，未知键重命名为 `redacted_key_NNN`；仅 `_NUMBER_KEYS`（坐标/尺寸/分数/配置数值）中的数字保留，未知字段数字替换为 `0`。
- 图片成员全部替换为固定合成占位字节并重命名为 `images/synthetic-figure-NNN.jpg`；ZIP 成员名默认拒绝：仅保留 `full.md`、`layout.json`、UUID 派生的规范文档名（`document_model.json`、`document_content_list.json`、`document_content_list_v2.json`）与合成图片名，其他名称重命名为 `member-<sha12>[.suffix]`；绝对路径、`..` 路径段、反斜杠/盘符路径直接 `ValueError` 拒绝；ZIP 固定时间戳、排序写入，保证确定性。
- 安全测试不再只匹配少量关键词：对每个 JSON 键与字符串值逐层校验（`_key_is_safe`/`_token_is_safe`），数值仅在白名单字段允许；扫描 ZIP **全部成员**（含 `_model.json`、`content_list*.json`、`layout.json`、`full.md`、图片与未知后缀成员）；成员名必须为规范/合成名且不得含路径逃逸；未知后缀成员载荷必须为空；校验图片为占位字节；校验 Paddle 保留坐标/分数但无原始文本；通过注入 secret 验证嵌套 JSON 与 ZIP 脱敏；验证重复生成 byte-identical；本地存在 `audit/v1.1-p0` 时对照全部原始非结构字符串确认无残留（干净克隆自动 skip 该审计对照项，其余 21 项强制通过）。
- 复查（PR #2 评审意见）后补齐的对抗测试：`test_unknown_json_keys_are_replaced_and_unsafe_keys_are_flagged`、`test_numbers_under_unknown_fields_are_removed_and_flagged`、`test_unknown_archive_member_names_are_renamed_and_traversal_is_rejected`、`test_zip_scanner_inspects_every_member_including_unknown_suffixes`、`test_zip_scanner_flags_path_traversal_member_names`。真实 Fixture 用 3.0.0 从审计包重建后字节与 SHA-256 完全不变（三个文件 SHA 见下表）。
- 新 Fixture（`fixtures.json` 登记）：

| 文件 | 字节 | SHA-256 |
|---|---:|---|
| `paddle_jobs_v2_ocrv6.jsonl` | 6107 | `1ebec7cc977c31c76a8a3435e5f3f8ddbdb8e68380b3dc60c07c2adc0e1efcc3` |
| `paddle_jobs_v2_structurev3.jsonl` | 31586 | `e8e135eef9f1e73323d5536b7254b6085cd619fabed23fd29f0282c40e5c3960` |
| `mineru_cloud_v4_page1.zip` | 5438 | `81e917b939ece07a533440eba69792bc7f3af01cb9b66c15b8710684d4fa1dca` |

### 2.2 P1.6 坐标可信度

- `PageGeometryAssessment` 统一记录 `trusted/warnings/problems/rotation/source_page_pt/visible_page_pt/expected_render_px/render_px/ocr_input_px`；相对误差按 `abs(pixel - expected) / expected`，宽高分别判断，容差 0.02。
- 生产入口：`engine.py` 每页构造 `PageContext` 调用 `verify_page_geometry` 与 `assess_page_geometry`，写入页面记录与 `processing.pages[].page_geometry`；Paddle/MinerU Adapter 在所有`alignment_status`判定中要求几何可信。
- 坐标帧拆分：`source_page`（未旋转 CropBox 左上原点的 PDF Point）、`provider_rendered_page`（渲染可见页像素，MinerU 内部 bbox 帧）、`ocr_input_image`（Provider OCR 输入像素帧）、`provider_coordinate_frame`（Provider 原始归一化/像素坐标）。原始 `provider_bbox` 始终保留；非法坐标返回 `None`，不裁剪；已知缩放/旋转通过显式变换映射并记录 `coordinate_transform` 与 `source_transform_id`。
- 真实 PDF 测试：`tests/unit/test_coordinate_trust.py` 使用 PyMuPDF 实际生成 PDF（非手工 `PageContext`），覆盖 0°/90°/180°/270° × DPI 72/144/200/300 共 16 组，并断言精确 PDF Point 值；另覆盖 CropBox 90°、非标准页面尺寸、OCR 输入缩放、页面尺寸不匹配、页面尺寸缺失、越界/反向/零面积，以及完整 `run_document` 离线生产链路。

### 2.3 P1.7 原始证据

- `evidence.py` 重写归档与一致性逻辑：文件新建/重用都必须有正确 Index；Index 损坏不静默当空；可从可信 Document Assets + 磁盘已验证文件恢复时写回 `recovery` 记录，否则返回明确错误；索引与资产双向比较；检测重复、缺失、篡改、路径逃逸、符号链接与磁盘孤儿文件。
- `providers/mineru.py` 将 ZIP 归档后的后续逻辑集中到 `_parse_archived_zip`，外层统一捕获 `ProviderError` 与任意异常并调用 `_attach_raw`，覆盖 ZIP 完整性、成员检查、图片提取、JSON 解析、Adapter 读取和结构结果转换；`engine.py` 在通用异常分支也通过 `getattr` 保留 `raw_payload_*`。
- `test_data_integrity.py` 新增场景 A–E、损坏 Index 恢复/失败、重复条目/资产、字段不匹配、路径与符号链接逃逸、磁盘孤儿文件及 MinerU 6 条真实失败路径测试。

### 2.4 P1.7 最终产物原子发布

- 目录：工作区 `output/.<doc_id>.staging/`，旧产物备份 `output/.<doc_id>.previous/`，正式 `output/<doc_id>/`。
- 状态：checkpoint Manifest 为 `artifact_state=processing`、`checkpoint=true`；完整候选为 `validated`；进入正式目录后写为 `published` 并记录 `published_at`。处理中只写 `checkpoint.document.json` / `checkpoint.document.md` / `checkpoint.manifest.json`，**不产生正式 `document.json`**。
- 发布流程：先校验 Schema，再对 staging 做 Asset 双向一致性校验，写候选 `document.json/document.md/manifest.json`，执行 `verify_manifest_artifacts`（文件摘要、文档字段、资产列表与磁盘摘要）后发布；旧有效产物在 staging→target 原子切换成功前保留，失败时恢复。
- 中断恢复：启动时检查 `.previous` 与 target：若 target 缺失则恢复旧产物；若 target 为 `validated` 则重新校验后完成 `published` 标记；中断或失败保留 staging/checkpoint，`resume=True` 从 staging checkpoint/候选或旧正式产物恢复，不删除 checkpoint；非 resume 重跑将遗留 checkpoint 归档到 `.checkpoints/` 而非删除。
- `output.py` 新增 `ARTIFACT_STATE_*` 与 `verify_manifest_artifacts`；测试通过注入 Schema 失败、Asset 失败、Manifest 失败、swap 前中断、swap 后中断，验证旧产物字节不变、不留下 completed 新正式产物、可恢复发布。

## 3. P0 Git 历史风险结论与清理方案

- 已生成 Git Bundle 备份：`audit/post-merge-review-20261231/backup/repo-before-history-review-20261231.bundle`（315,615 bytes，包含全部 refs；`audit/` 被 `.gitignore` 忽略，仅本地保留）。
- 首次进入公开历史的 Commit：`818ae5205d9de492d4379f318022963dd6895c8f`（`git log --all -- tests/fixtures/providers/` 仅该提交）。该提交经 PR #1 合并进入 `main`（`7fba80c`），并存在于 `remediation/p1.6-p1.8` 分支。
- 公开面评估（核查时点）：仓库为 `PUBLIC`，`forkCount=0`、`stargazerCount=0`；GitHub Actions 运行记录 52966229572（PR #1）与 52966530250（main push）均成功，缓存/制品可能保留旧构建快照；本地其他副本与本 Bundle 仍含旧内容。
- 风险结论：受影响的**旧版** Fixture（含原始文档文本、真实签名 URL 等）仍可从公开 Git 历史恢复；本轮新 Fixture 已安全替换当前树，但不会自动抹除历史对象。
- 历史清理方案（**未执行，需用户明确授权**）：
  1. 在完整备份（上述 Bundle）确认可恢复后，用 `git filter-repo` 限定重写 `tests/fixtures/providers/` 历史（替换 818ae52 及合并提交中的旧 Fixture blob），或经负责人决策采用新的干净仓库/重写提交；
  2. 强制推送被重写的 `main`、`remediation/p1.6-p1.8`、当前整改分支到 origin（会改写公开历史，必须获得授权）；
  3. 联系 GitHub Support 清理旧对象缓存、PR 差异缓存与 Actions 缓存/制品，确认旧提交不可再访问；
  4. 通知已有克隆者重新克隆，审查本地/第三方镜像副本。
  未经用户明确授权，本轮未对 `main` 执行任何历史重写或强制推送。
- 复查意见采纳：评审建议**清理公开历史中的旧 Fixture**，但明确“不要现在直接强推”，需先协调其他副本并联系 GitHub Support 处理缓存/PR 引用。本轮维持该边界：未执行重写/强推；Bundle 备份按含旧 Fixture 的敏感材料保管（仅本地 `audit/` 忽略目录，不建议外传）。正式清理需用户明确授权后按上述步骤实施，并同步联系 GitHub Support。
- 无原始审计包时的对照结论：本轮在本地存在 `audit/v1.1-p0` 时完成原始串对照；`audit/` 不入库，干净克隆中该对照测试 skip，其余安全测试强制运行。

## 4. 验收测试结果

### 4.1 本地（工作区，含私有 `audit/`；代码提交 `9e5e5e6`）

| 命令 | 结果 |
|---|---|
| `ruff check .` | All checks passed |
| `python -m pytest -q`（当前脏工作区，含并行未提交 routing/preflight 修改） | 241 passed, 1 failed（失败项为既有路由测试 `test_mineru_replay_through_engine_passes_v11_schema`，由工作区并行 routing 阈值修改引起，不在本分支；本分支 CI 干净环境全通过） |
| `python -m pytest -q tests/unit/test_provider_fixtures.py` | **22 passed** |
| `python -m pytest -q tests/unit/test_coordinate_trust.py` | **45 passed** |
| `python -m pytest -q tests/unit/test_data_integrity.py` | **33 passed** |
| `python -m pytest -q tests/integration` | **1 passed**（离线端到端，无真实 API Key、无付费调用） |
| `python -m pdf_recognition_engine.cli validate examples/document.sample.json` | `valid: true` |
| `python -m pdf_recognition_engine.cli validate examples/correction_example.json` | `valid: true` |

### 4.2 干净克隆（无 `audit/`，不依赖本机缓存）

分别在独立临时目录克隆分支提交并重新安装依赖（`uv sync --extra dev --python <version>`）并执行；最新结果取自 GitHub Actions 干净环境（`9e5e5e6`，run 52982529723，Python 3.11/3.12 一致）：

| 检查项 | Python 3.11 | Python 3.12 |
|---|---|---|
| `ruff check .` | All checks passed | All checks passed |
| 完整 `pytest -q` | **230 passed, 11 skipped** | **230 passed, 11 skipped** |
| Fixture 回放 + 集成测试 | **22 passed, 1 skipped** | **22 passed, 1 skipped** |
| Schema 校验（`document.sample.json`、`correction_example.json`） | valid / valid | valid / valid |
| `uv build` | sdist + wheel 构建成功（1.1.0） | sdist + wheel 构建成功（1.1.0） |

> 干净克隆的 11 项 skip 全部是依赖私有 `audit/` 的可选回放（`test_real_provider_outputs.py` 5 项、`test_engine_v11_pipeline.py` 5 项 `@needs_audit`、`test_provider_fixtures.py` 1 项审计重建对照）；强制 Fixture 回放与离线端到端测试均执行通过。构建前已清理测试临时目录。

### 4.3 GitHub Actions 实际运行结果

| Workflow Run ID | 事件 / 分支 | 提交 | 结果 |
|---|---|---|---|
| 52966229572 | PR #1 / `remediation/p1.6-p1.8` | 818ae52 | success（Python 3.11、3.12） |
| 52966530250 | push `main`（PR #1 合并） | 7fba80c | success（Python 3.11、3.12） |
| 52973655223 | PR #2 / `remediation/post-merge-review-20261231` | bca3e61 | success（Python 3.11、3.12） |
| 52974989883 | PR #2 文档提交 | b5eeb5a | success（Python 3.11、3.12） |
| 52982529723 | PR #2 复查缺口修复 | 9e5e5e6 | **success**（Python 3.11、3.12：Ruff、全量 pytest 230 passed/11 skipped、Fixture 回放 22 passed/1 skipped、SHA-256、Schema 校验、`python -m build`；不使用真实 API 凭证） |

> 本地测试与 CI 的差异：本地工作区包含私有 `audit/`，且当前存在并行未提交的 routing/preflight 修改（不在本分支），因此本地全量运行显示 241 passed / 1 failed（该失败为既有路由测试，由并行阈值修改引起）；CI 干净环境无 `audit/`，230 passed / 11 skipped（skip 均为需私有审计包的可选回放）。两者均执行强制 Fixture 回放、坐标、数据完整性、离线端到端及 Schema 校验，无真实 API Key、无 API 费用。

## 5. 未解决问题与 NOT_VERIFIED

| 项 | 状态 | 说明 |
|---|---|---|
| Paddle 表格单元格定位 | **NOT_VERIFIED** | 未获得真实表格单元格几何证据，只保留块级 bbox 与警告；本轮未宣称通过 |
| MinerU 表格单元格定位 | **NOT_VERIFIED** | 同上 |
| MinerU `model.json.score` 语义 | **NOT_VERIFIED** | 仍只记录在 `provider_internal_scores`，不作为 OCR 分数，不参与决策 |
| 真实盲测准确率 | **未验证** | 缺少完整人工标准答案与账号计费/远端数据策略确认，未宣称准确率 |
| 历史 Fixture 内容仍存在于公开 Git 历史（818ae52 及合并提交） | **待用户授权处理** | Bundle 已备份，当前树已安全替换；重写公开历史与强制推送需用户明确授权，本轮未执行 |
| GitHub 缓存/制品/克隆副本中可能残留旧 Fixture | **待清理** | 需按 §3 方案联系 GitHub 清理并通知克隆者；不在本地可控范围 |
| PR #2 正式 GitHub Review | **待另一账号完成** | 当前连接账号为 PR 作者，GitHub 不允许对自身 PR 提交 `REQUEST_CHANGES`；本轮复查意见已通过消息反馈并全部修复，仍需由另一 GitHub 账号完成正式审查 |

## 6. 交付物清单

1. 完整源码修改（`src/pdf_recognition_engine/` 相关模块）。
2. P0 脱敏 Fixture（3 个文件，`fixture_version=2.0.0`）。
3. 更新后的 `tests/fixtures/providers/fixtures.json` 与 `PROVENANCE.md`。
4. 新增/扩充单元测试（`test_provider_fixtures.py`、`test_coordinate_trust.py`、`test_data_integrity.py` 等）。
5. 离线端到端测试（既有测试全部通过，无新增付费/联网依赖）。
6. 更新后的技术文档（本报告及 `P1.6_P1.8_REMEDIATION_REPORT.md`）。
7. 本独立整改报告。
8. Git Commit 信息：
   - 代码/测试/Fixture：`bca3e61c1397cc01a740207e39c941c3ef21a0df` — `fix(POST-MERGE-REVIEW-01): 脱敏 Fixture、坐标可信度、证据一致性与原子发布整改`
   - 文档与 `.gitignore`：`b5eeb5a` — `docs(POST-MERGE-REVIEW-01): 新增独立整改报告并更新 P1.6-P1.8 报告状态`
   - 复查缺口修复：`9e5e5e6` — `fix(P0): 补齐 Fixture 脱敏在未知键、数字、成员名与扫描器上的缺口`（sanitiser 3.0.0）
   - 本次复查文档更新：后续文档提交（见分支 `git log -3`）
9. 测试运行结果（见 §4）。
10. 未解决问题清单（见 §5）。
