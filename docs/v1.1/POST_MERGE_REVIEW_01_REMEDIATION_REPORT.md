# PDF Recognition Engine｜合并后独立 Review 整改报告

- 任务编号：`POST-MERGE-REVIEW-01`
- 仓库：`https://github.com/jinking/pdf-recognition-engine`（PUBLIC）
- 基线：`aa0339313d31dede5c53b28043b6e2ba7cd7fc47`
- 上一轮整改 Commit：`818ae5205d9de492d4379f318022963dd6895c8f`（分支 `remediation/p1.6-p1.8`，PR #1 已合并）
- 合并 Commit：`7fba80ccf42d3f5754525e0035e60907ed36716a`（`main` 基线）
- 本轮整改分支：`remediation/post-merge-review-20261231`
- 本轮代码 Commit：`bca3e61c1397cc01a740207e39c941c3ef21a0df`、`b5eeb5a`（文档）、`9e5e5e6`（复查缺口修复，sanitiser 3.0.0）、`f6bce41`（复查文档）、`82802b0`（复查：拒绝 `$` 前缀未知键）、`85dd7ac`（定点修复：布尔/null、枚举语义、ZIP 重复成员、DPI 有限性、Index 损坏证据链路）；后续文档提交见分支 `git log`
- 本轮 PR：#2（https://github.com/jinking/pdf-recognition-engine/pull/2），未合并 `main`

## 0. 执行边界与工作区状态

- 分支从最新 `main`（`7fba80c`，包含 PR #1 合并提交）创建；未覆盖其他提交。
- 未执行 `git reset --hard`、未丢弃用户未提交修改、未重写 `main` 历史、未强制推送。
- 工作区原有用户未提交修改（`README.md`、`src/pdf_recognition_engine/benchmark.py`、`src/pdf_recognition_engine/benchmark_scoring.py` 等）保持原状，**不在本轮 PR 中**。本轮 PR 只包含本任务的源码、Fixture、测试和文档修改。

## 1. 问题与整改总表

| 编号 | 问题 | 原因 | 修改文件 | 新增测试 | 实际结果 |
|---|---|---|---|---|---|
| P0-01 | 公开 Fixture 泄漏真实文档内容与签名 URL | MinerU `*_model.json` 直接复制原始文件；Paddle Fixture 保留真实签名 URL/图片字段；MinerU `content_list_v2` 残留下页脚文本 | `tests/fixtures/providers/build_fixtures.py`、`fixtures.json`、三个 Fixture 文件、`PROVENANCE.md` | `test_provider_fixtures.py` 安全/确定性测试（初版 17 项，复查补齐 22 项，本轮定点修复后 27 项） | 通过：递归默认拒绝 sanitiser 4.0.0 重建，原审计包对照无原始串残留；强制测试全部通过（本地含 `audit/` 时 27 passed；干净环境 26 passed/1 skipped）；SHA-256 与 Manifest 匹配；两次重建 byte-identical；历史风险已记录并备份 Bundle（详见 §3） |
| P0-02 | 复查发现五类默认放行缺口：未知 JSON 键（含 `$` 前缀）/未知字段数字/ZIP 未知成员名/ZIP 扫描器跳过未知后缀 | 键名、数值与成员名校验非白名单；扫描器只遍历已知后缀；`$` 前缀键曾被特殊放行 | `tests/fixtures/providers/build_fixtures.py`、`PROVENANCE.md`、`fixtures.json`、`tests/unit/test_provider_fixtures.py` | 新增 6 项对抗测试（未知键、`$` 前缀未知键、未知数值、非规范成员名与路径逃逸、ZIP 未知后缀载荷、ZIP 路径逃逸） | 通过：未知键（含 `$` 前缀）→`redacted_key_NNN`、未知字段数字→`0`、非规范成员名→`member-<sha12>`、路径逃逸直接拒绝、ZIP 扫描全部成员且未知后缀非空即失败；真实 Fixture 字节与 SHA-256 不变 |
| P0-03 | 布尔值与 `null` 可绕过脱敏 | 脱敏器未对 `bool`/`None` 按字段白名单处理，未知字段的 `true/false/null` 原样保留；扫描器同样未检查 | `tests/fixtures/providers/build_fixtures.py`（`_BOOL_KEYS`/`_NULL_KEYS`/`_DROP`）、`PROVENANCE.md`、`tests/unit/test_provider_fixtures.py` | `test_boolean_and_null_values_under_unknown_fields_are_dropped_and_flagged`、`test_boolean_and_null_bypass_is_flagged_in_jsonl_and_zip` | 通过：布尔仅在 `_BOOL_KEYS` 保留、`null` 仅在 `_NULL_KEYS` 保留，其余字段（含嵌套对象与列表元素）删除；扫描器对非白名单字段的布尔/`null` 报 finding；嵌套 JSON/JSONL/ZIP 对抗测试通过 |
| P0-04 | 扫描器对枚举值放行过宽 | `_token_is_safe()` 对任意字符串放行 `_ALLOWED_ENUM_VALUES`（含 `text`/`table`/`image`），`{"rec_texts": ["text"]}` 被误判安全 | `tests/fixtures/providers/build_fixtures.py`（`_token_is_safe(value, *, key=None)`、`_key_is_safe`）、`tests/unit/test_provider_fixtures.py` | `test_enum_values_are_only_accepted_under_enum_fields` | 通过：枚举值仅在属于 `_ENUM_KEYS` 的字段且值在 `_ALLOWED_ENUM_VALUES` 内时放行；`rec_texts`/`text`/`content` 中出现枚举词即报 finding 并被脱敏为合成文本，`label` 等枚举字段正常放行；逐层字符串断言同步传入字段名 |
| P0-05 | ZIP 重复成员名可能绕过扫描 | 扫描器用 `namelist()`/`read(name)` 读取，同名成员只检查最后一个 | `tests/fixtures/providers/build_fixtures.py`（`archive.infolist()` / `archive.read(info)`）、`tests/unit/test_provider_fixtures.py` | `test_zip_scanner_rejects_duplicate_member_names_and_checks_every_entry` | 通过：逐 `ZipInfo` 读取全部成员；重复成员名直接报 `duplicate archive member name` 并判不安全（秘密内容在先或在后两种顺序均被拦截）；构建器遇重复成员输入抛 `ValueError` 拒绝 |
| P1-01 | 页面几何 DPI 计算公式错误 | `pixel_width / expected * 72` 将已由页面尺寸与 DPI 推导出的预期像素再次缩放；且 `verify_page_geometry` 未被生产链路调用 | `regions/coords.py`、`engine.py`、`adapters/paddle_v2.py`、`adapters/mineru_v4.py` | `test_geometry_relative_error_uses_actual_vs_expected_pixel_formula`、`test_real_pdf_rotations_and_dpis_assert_exact_pdf_point_values` 等 | 通过：改用 `abs(pixel - expected) / expected`，阈值 0.02；`assess_page_geometry` 缺失尺寸/旋转非法/DPI 缺失/尺寸不匹配均判不可信；`engine.py` 统一调用 `verify_page_geometry` 并写入 `processing.pages[].page_geometry` 与页面 `page_geometry` |
| P1-02 | 旋转页面坐标与坐标帧不完整 | 旋转后可见宽高交换未在几何校验中区分；内部像素 bbox 与源页/OCR 输入/provider 帧混用；不可信几何仍可能产生 verified 坐标 | `regions/coords.py`、`regions/__init__.py`、`adapters/paddle_v2.py`、`adapters/mineru_v4.py`、`engine.py` | `test_coordinate_trust.py` 扩充至 54 项（本项 45 项 + DPI/有限性 9 项）：0/90/180/270 × DPI 72/144/200/300（16 组合）、CropBox、非标准尺寸、OCR 输入缩放、尺寸不匹配、页面尺寸缺失、越界/反向/零面积、生产管线、缺失 DPI 与 NaN/Infinity 几何 | 通过：16 组真实 PDF 断言精确 PDF Point 值；CropBox 90° 断言 `[20,210,50,270]`；缩放 OCR 输入断言 `[20,180,50,240]` 并记录 `coordinate_transform`；不可信几何下 `alignment_status=unverified`、block `bbox=null`、原始 `provider_bbox` 保留且不裁剪；内部 MinerU 像素帧改为 `provider_rendered_page` |
| P1-02a | DPI 可信度的自证循环与 NaN/Infinity 失效 | `PageContext.effective_dpi` 在 `render_dpi` 缺失时由页面宽度与像素宽度反推，随后 `expected_render_pixels()` 又用该推导值计算预期宽度，比较失去独立验证意义；几何校验未检查有限性，NaN 可使相对误差比较失效 | `regions/models.py`、`regions/coords.py`、`tests/unit/test_coordinate_trust.py`、旧测试夹具（`test_provider_normalization.py`、`test_paddle_v2_adapter.py`）补 `render_dpi=144.0` | `test_missing_render_dpi_is_never_trusted_and_derived_dpi_is_separate`、`test_non_finite_or_invalid_geometry_is_never_trusted`（8 组参数化） | 通过：移除 `effective_dpi`，拆分为仅记录真实值的 `recorded_dpi` 与仅作诊断的 `derived_dpi`；`expected_render_pixels()` 只使用 `recorded_dpi`；缺失/非有限/非正 DPI 一律判不可信并给出问题消息；页面宽高、像素宽高、DPI、旋转均做 `math.isfinite()`，评估结果全部为有限数值或 `None` |
| P1-03 | 原始文件已写但 Index 缺失，重试 reused 跳过 Index 更新 | `archive_provider_payload` 仅在新建文件时更新 Index；损坏 Index 被静默当空或覆盖 | `evidence.py` | `test_scenario_a_existing_file_without_index_is_reindexed_on_archive`、`test_scenario_b_wrong_index_sha_is_detected_and_repaired`、`test_scenario_c_corrupt_index_is_recovered_with_a_recorded_event`、`test_scenario_c_unrecoverable_corrupt_index_fails_explicitly`、`test_corrupt_index_is_never_silently_overwritten_by_archive` | 通过：新建与重用都保证 Index 记录存在且匹配；损坏 Index 可恢复时记录 `recovery` 事件，不可恢复时明确失败；archive 遇到损坏 Index 抛出 `ProviderEvidenceError` 而不静默覆盖 |
| P1-04 | 资产一致性只有单向检查，缺少元数据、重复、路径逃逸与符号链接检查 | 仅校验 `Provider Index -> Document Assets` 的部分字段与文件存在性 | `evidence.py` | 场景 D/E 测试、`test_duplicate_index_entries_and_duplicate_asset_ids_are_detected`、`test_index_and_document_asset_field_mismatches_are_detected`、`test_asset_and_index_path_escapes_are_detected`、`test_symlink_escape_is_detected`、`test_unregistered_provider_file_on_disk_is_detected` | 通过：双向核对 asset_id/path/sha256/bytes/provider/page_number/api_version/type/kind/model/task_type；检测重复 Index Entry、重复 Asset ID、字段缺失/不匹配、丢失/篡改文件、Index 缺失或损坏、路径逃逸、符号链接逃逸、磁盘孤儿文件 |
| P1-05 | MinerU 下载 ZIP 后失败路径未关联原始证据 | ZIP 归档后的完整性/成员/图片/JSON/Adapter/结果转换异常有些直接抛出，未附加 `raw_payload_*`；Provider Index 损坏时 ZIP 已写盘但异常不携带原始资产标识 | `providers/mineru.py`、`evidence.py`、`engine.py` | `test_data_integrity.py` 9 个真实失败路径测试：既有 6 条（invalid zip、ZIP 成员限制、图片提取 OSError、深层嵌套 JSON/`RecursionError`、成员 CRC 读取失败、结构化结果转换异常）+ 本轮 3 条 Index 损坏链路（`test_archive_error_on_corrupt_index_carries_raw_payload_identity`、`test_mineru_corrupt_index_failure_keeps_raw_zip_identity`、`test_engine_failed_attempt_keeps_raw_zip_when_provider_index_is_corrupt`） | 通过：9 条路径均保留 `raw_payload_asset_id/sha256/bytes`、归档文件与 Index 一致；Index 损坏时不改写已归档 ZIP 与损坏 Index，MinerU 将 `ProviderEvidenceError` 包装为 `ProviderError(code="provider_evidence_error")`，engine 的失败 Attempt 记录 raw 三元组；失败信息不含 API Token/Authorization |
| P1-06 | 校验失败仍可能留下 completed 正式产物 | 每页处理直接写正式 `output/doc_*/document.json`；最终 Schema/Asset 校验后置；无 staging 与发布状态 | `engine.py`、`output.py` | `test_successful_publish_marks_manifest_published_and_removes_staging`、Schema 失败注入（新产物/已有产物）、Asset 失败注入、Manifest 失败+续跑、发布中断（两步切换前/后）共 7 项 | 通过：staging 独立保存 `checkpoint.document.json`（`artifact_state=processing`）；最终候选通过 Schema → Asset 双向一致性 → Manifest 校验后才进入可恢复发布流程；Manifest 区分 `processing`/`validated`/`published`；失败不产生新正式 `document.json`，旧有效产物字节不变；中断后可从 staging/checkpoint 恢复续跑 |
| P1-06a | 发布语义表述：两次目录重命名不是单次原子交换 | `target→previous`、`staging→target` 两步之间存在正式目录短暂缺失窗口，且假设单进程 CLI 无并发读者 | `engine.py` 文档字符串、`tests/unit/test_data_integrity.py` 注释、本报告与 `P1.6_P1.8_REMEDIATION_REPORT.md` | 注释/文档核对；既有中断恢复注入测试保持通过 | 通过：统一称为 **可恢复发布（recoverable publish）**，明确不是单次原子交换、并发读者不在支持范围；若要单次原子切换需改为版本目录 + 原子指针切换（本轮仅澄清语义，未改架构与逻辑） |
| P2-01 | 整改报告与 GitHub 实际状态不一致 | 旧报告含本地绝对路径、错误仓库地址、未合并/未触发 CI 的过期表述 | `docs/v1.1/P1.6_P1.8_REMEDIATION_REPORT.md`、本报告 | 文档核对 | 通过：删除本地绝对路径；更新 PR #1 已合并、合并 Commit、Actions 实际运行；区分本地与 CI；保留全部 NOT_VERIFIED，未将任何 NOT_VERIFIED 改为通过 |

## 2. 关键实现说明

### 2.1 P0 Fixture 脱敏

- `tests/fixtures/providers/build_fixtures.py`（`sanitizer_version=4.0.0`）为**递归默认拒绝**：遍历字典/列表/字符串任意层级，按字段角色替换 OCR 文本、公式、表格 HTML 文本节点、Markdown、文档名、UUID、图片路径、签名 URL 与 log id；**键名、数值、布尔值、`null` 同样白名单**——仅 `_KNOWN_KEYS` 中的结构键原样保留，未知键（含 `$` 前缀键）重命名为 `redacted_key_NNN`；仅 `_NUMBER_KEYS` 中的数字保留，未知字段数字替换为 `0`；布尔与 `null` 仅在 `_BOOL_KEYS` / `_NULL_KEYS` 中保留，其它字段直接删除（含嵌套对象与列表元素）。扫描器与脱敏器使用同一套白名单规则。
- 枚举值不再全局放行：`_token_is_safe(value, *, key=None)` 仅当 `key` 属于 `_ENUM_KEYS` 且值在 `_ALLOWED_ENUM_VALUES` 内才接受枚举词；`_key_is_safe` 独立校验键名，不再复用值校验函数。`{"rec_texts": ["text"]}` 这类字段语义不匹配的枚举词会被报 finding 并在脱敏时替换为合成文本。
- ZIP 扫描器与构建器统一使用 `archive.infolist()` 逐 `ZipInfo` 读取：重复成员名直接判定不安全（无论秘密内容出现在前还是在后），构建器读取含重复成员名的 ZIP 时抛 `ValueError` 拒绝。
- 图片成员全部替换为固定合成占位字节并重命名为 `images/synthetic-figure-NNN.jpg`；ZIP 成员名默认拒绝：仅保留 `full.md`、`layout.json`、UUID 派生的规范文档名（`document_model.json`、`document_content_list.json`、`document_content_list_v2.json`）与合成图片名，其他名称重命名为 `member-<sha12>[.suffix]`；绝对路径、`..` 路径段、反斜杠/盘符路径直接 `ValueError` 拒绝；ZIP 固定时间戳、排序写入，保证确定性。
- 安全测试不再只匹配少量关键词：对每个 JSON 键与字符串值逐层校验（`_key_is_safe`/`_token_is_safe(value, key=key)`），数值、布尔与 `null` 仅在白名单字段允许；扫描 ZIP **全部成员**（含 `_model.json`、`content_list*.json`、`layout.json`、`full.md`、图片与未知后缀成员）；成员名必须为规范/合成名且不得含路径逃逸，重复成员名直接失败；未知后缀成员载荷必须为空；校验图片为占位字节；校验 Paddle 保留坐标/分数但无原始文本；通过注入 secret 验证嵌套 JSON、JSONL 与 ZIP 脱敏；验证重复生成 byte-identical；本地存在 `audit/v1.1-p0` 时对照全部原始非结构字符串确认无残留（干净克隆自动 skip 该审计对照项，其余 26 项强制通过）。
- 复查（PR #2 评审意见）后补齐的对抗测试：`test_unknown_json_keys_are_replaced_and_unsafe_keys_are_flagged`、`test_dollar_prefixed_unknown_keys_are_flagged_in_jsonl_and_zip`、`test_numbers_under_unknown_fields_are_removed_and_flagged`、`test_unknown_archive_member_names_are_renamed_and_traversal_is_rejected`、`test_zip_scanner_inspects_every_member_including_unknown_suffixes`、`test_zip_scanner_flags_path_traversal_member_names`、`test_boolean_and_null_values_under_unknown_fields_are_dropped_and_flagged`、`test_boolean_and_null_bypass_is_flagged_in_jsonl_and_zip`、`test_enum_values_are_only_accepted_under_enum_fields`、`test_zip_scanner_rejects_duplicate_member_names_and_checks_every_entry`。真实 Fixture 用 4.0.0 从审计包重建后字节与 SHA-256 完全不变（三个文件 SHA 见下表）。
- 新 Fixture（`fixtures.json` 登记）：

| 文件 | 字节 | SHA-256 |
|---|---:|---|
| `paddle_jobs_v2_ocrv6.jsonl` | 6107 | `1ebec7cc977c31c76a8a3435e5f3f8ddbdb8e68380b3dc60c07c2adc0e1efcc3` |
| `paddle_jobs_v2_structurev3.jsonl` | 31586 | `e8e135eef9f1e73323d5536b7254b6085cd619fabed23fd29f0282c40e5c3960` |
| `mineru_cloud_v4_page1.zip` | 5438 | `81e917b939ece07a533440eba69792bc7f3af01cb9b66c15b8710684d4fa1dca` |

### 2.2 P1.6 坐标可信度

- `PageGeometryAssessment` 统一记录 `trusted/warnings/problems/rotation/source_page_pt/visible_page_pt/expected_render_px/render_px/ocr_input_px`；相对误差按 `abs(pixel - expected) / expected`，宽高分别判断，容差 0.02。
- DPI 来源拆分：`PageContext.recorded_dpi` 只接受显式记录的真实 `render_dpi`（缺失、非数、非有限或 ≤0 返回 `None`），`PageContext.derived_dpi` 仅由页面宽高与像素反推、只作诊断信息展示；`expected_render_pixels()` 仅使用 `recorded_dpi`，缺失真实 DPI 时返回 `None` 并在几何评估中记 `Render DPI is missing; rendered pixel size cannot be cross-checked`，**不会**静默标记可信。页面宽高、像素宽高、DPI 与旋转在进入计算前均做 `math.isfinite()` 与正数/合法值校验，非有限输入判不可信且输出不产生 NaN/Infinity。
- 生产入口：`engine.py` 每页构造 `PageContext` 调用 `verify_page_geometry` 与 `assess_page_geometry`，写入页面记录与 `processing.pages[].page_geometry`；Paddle/MinerU Adapter 在所有`alignment_status`判定中要求几何可信。
- 坐标帧拆分：`source_page`（未旋转 CropBox 左上原点的 PDF Point）、`provider_rendered_page`（渲染可见页像素，MinerU 内部 bbox 帧）、`ocr_input_image`（Provider OCR 输入像素帧）、`provider_coordinate_frame`（Provider 原始归一化/像素坐标）。原始 `provider_bbox` 始终保留；非法坐标返回 `None`，不裁剪；已知缩放/旋转通过显式变换映射并记录 `coordinate_transform` 与 `source_transform_id`。
- 真实 PDF 测试：`tests/unit/test_coordinate_trust.py` 使用 PyMuPDF 实际生成 PDF（非手工 `PageContext`），覆盖 0°/90°/180°/270° × DPI 72/144/200/300 共 16 组，并断言精确 PDF Point 值；另覆盖 CropBox 90°、非标准页面尺寸、OCR 输入缩放、页面尺寸不匹配、页面尺寸缺失、越界/反向/零面积，以及完整 `run_document` 离线生产链路。

### 2.3 P1.7 原始证据

- `evidence.py` 重写归档与一致性逻辑：文件新建/重用都必须有正确 Index；Index 损坏不静默当空；可从可信 Document Assets + 磁盘已验证文件恢复时写回 `recovery` 记录，否则返回明确错误；索引与资产双向比较；检测重复、缺失、篡改、路径逃逸、符号链接与磁盘孤儿文件。
- `providers/mineru.py` 将 ZIP 归档后的后续逻辑集中到 `_parse_archived_zip`，外层统一捕获 `ProviderError` 与任意异常并调用 `_attach_raw`，覆盖 ZIP 完整性、成员检查、图片提取、JSON 解析、Adapter 读取和结构结果转换；`engine.py` 在通用异常分支也通过 `getattr` 保留 `raw_payload_*`。
- Provider Index 损坏时的证据链路：`archive_provider_payload()` 在 ZIP 已写盘后才发现 Index 损坏并抛出 `ProviderEvidenceError` 时，异常本身携带 `raw_payload_asset_id/sha256/bytes`；`MinerUProvider.parse_page` 捕获后包装为 `ProviderError(code="provider_evidence_error")` 并调用 `attach_raw_payload()`；engine 的失败 Attempt 因此仍记录原始 ZIP 的 `raw_payload_asset_id/sha256/bytes`，归档 ZIP 与损坏 Index 原样保留、不被覆盖。对应 3 项回归测试覆盖 archive 层、MinerU 层与 engine `_process_page` 端到端链路。
- `test_data_integrity.py` 共 36 项，覆盖场景 A–E、损坏 Index 恢复/失败、重复条目/资产、字段不匹配、路径与符号链接逃逸、磁盘孤儿文件、MinerU 9 条真实失败路径（含 Index 损坏链路）与可恢复发布。

### 2.4 P1.7 最终产物可恢复发布（recoverable publish）

> 语义澄清：本流程采用 `target→previous`、`staging→target` 两次目录重命名完成替换，**不是单次原子目录交换**，两次重命名之间正式目录会短暂缺失。它面向**单进程 CLI**：崩溃中断可由下次运行的 `_recover_interrupted_publish()` 修复，因此准确表述为**可恢复发布**。并发读者或要求零窗口可见性的场景不在当前支持范围；如未来需要，应改为版本目录 + 原子指针切换（本轮只澄清文档与注释，未改变发布逻辑）。

- 目录：工作区 `output/.<doc_id>.staging/`，旧产物备份 `output/.<doc_id>.previous/`，正式 `output/<doc_id>/`。
- 状态：checkpoint Manifest 为 `artifact_state=processing`、`checkpoint=true`；完整候选为 `validated`；进入正式目录后写为 `published` 并记录 `published_at`。处理中只写 `checkpoint.document.json` / `checkpoint.document.md` / `checkpoint.manifest.json`，**不产生正式 `document.json`**。
- 发布流程：先校验 Schema，再对 staging 做 Asset 双向一致性校验，写候选 `document.json/document.md/manifest.json`，执行 `verify_manifest_artifacts`（文件摘要、文档字段、资产列表与磁盘摘要）后执行两步发布；旧有效产物保留到正式目录完成切换，失败时恢复。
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

### 4.1 本地（本分支检出，不含私有 `audit/`；代码提交 `85dd7ac`，Python 3.12）

| 命令 | 结果 |
|---|---|
| `ruff check .` | All checks passed |
| `python -m pytest -q` | **247 passed, 11 skipped**（skip 均为依赖私有 `audit/` 的可选回放；本地提供 `audit/` 时 11 项跳过项全部执行，共 258 passed） |
| `python -m pytest -q tests/unit/test_provider_fixtures.py` | **26 passed, 1 skipped**（skip 为需本地 `audit/` 的重建对照项；本地含 `audit/` 时 27 passed） |
| `python -m pytest -q tests/unit/test_coordinate_trust.py` | **54 passed** |
| `python -m pytest -q tests/unit/test_data_integrity.py` | **36 passed** |
| `python -m pytest -q tests/integration` | **1 passed**（离线端到端，无真实 API Key、无付费调用） |
| `python -m pdf_recognition_engine.cli validate examples/document.sample.json` | `valid: true` |
| `python -m pdf_recognition_engine.cli validate examples/correction_example.json` | `valid: true` |

### 4.2 干净环境（CI，无 `audit/`，不依赖本机缓存）

分别在独立临时目录克隆分支提交并重新安装依赖（`uv sync --extra dev --python <version>`）并执行；最新结果取自 GitHub Actions 干净环境（`85dd7ac`，run 53093010867，Python 3.11/3.12 一致）：

| 检查项 | Python 3.11 | Python 3.12 |
|---|---|---|
| `ruff check src tests` | All checks passed | All checks passed |
| 完整 `pytest -q` | **248 passed, 11 skipped** | **248 passed, 11 skipped** |
| 强制 Fixture 回放 + 集成测试（`test_provider_fixtures.py tests/integration`） | **27 passed, 1 skipped** | **27 passed, 1 skipped** |
| Fixture 完整性（`test_provider_fixtures.py -k sha256`） | 1 passed, 26 deselected | 1 passed, 26 deselected |
| Schema 校验（`document.sample.json`、`correction_example.json`） | valid / valid | valid / valid |
| `python -m build` | sdist + wheel 构建成功（1.1.0） | sdist + wheel 构建成功（1.1.0） |

> 干净环境的 11 项 skip 全部是依赖私有 `audit/` 的可选回放（`test_real_provider_outputs.py` 5 项、`test_engine_v11_pipeline.py` 5 项 `@needs_audit`、`test_provider_fixtures.py` 1 项审计重建对照）；强制 Fixture 回放（26 项）与离线端到端测试均执行通过。本地 macOS 收集 258 项（247 passed/11 skipped），CI 干净环境收集 259 项（248 passed/11 skipped）。

### 4.3 GitHub Actions 实际运行结果

| Workflow Run ID | 事件 / 分支 | 提交 | 结果 |
|---|---|---|---|
| 52966229572 | PR #1 / `remediation/p1.6-p1.8` | 818ae52 | success（Python 3.11、3.12） |
| 52966530250 | push `main`（PR #1 合并） | 7fba80c | success（Python 3.11、3.12） |
| 52973655223 | PR #2 / `remediation/post-merge-review-20261231` | bca3e61 | success（Python 3.11、3.12） |
| 52974989883 | PR #2 文档提交 | b5eeb5a | success（Python 3.11、3.12） |
| 52982529723 | PR #2 复查缺口修复 | 9e5e5e6 | success（Python 3.11、3.12：Ruff、全量 pytest 230 passed/11 skipped、Fixture 回放 22 passed/1 skipped、SHA-256、Schema 校验、`python -m build`；不使用真实 API 凭证） |
| 52982853706 | PR #2 复查文档提交 | f6bce41 | success（Python 3.11、3.12） |
| 53090779002 | PR #2 拒绝 `$` 前缀未知键 | 82802b0 | success（Python 3.11、3.12） |
| 53093010867 | PR #2 定点修复（布尔/null、枚举语义、ZIP 重复成员、DPI、Index 损坏证据链路） | 85dd7ac | **success**（Python 3.11、3.12：Ruff、全量 pytest 248 passed/11 skipped、强制 Fixture 回放 27 passed/1 skipped、Fixture SHA-256、Schema 校验、`python -m build`；不使用真实 API 凭证） |

> 本地与 CI 的差异：本地检出不含私有 `audit/` 时 247 passed / 11 skipped，提供 `audit/` 时 11 项审计回放全部执行（258 passed）；CI 干净环境无 `audit/`，248 passed / 11 skipped（skip 均为需私有审计包的可选回放）。两者均执行强制 Fixture 回放、坐标、数据完整性、离线端到端及 Schema 校验，无真实 API Key、无 API 费用。本报告的文档提交随后续 push 触发 CI，结果见 PR #2 Checks。

## 5. 未解决问题与 NOT_VERIFIED

| 项 | 状态 | 说明 |
|---|---|---|
| Paddle 表格单元格定位 | **NOT_VERIFIED** | 未获得真实表格单元格几何证据，只保留块级 bbox 与警告；本轮未宣称通过 |
| MinerU 表格单元格定位 | **NOT_VERIFIED** | 同上 |
| MinerU `model.json.score` 语义 | **NOT_VERIFIED** | 仍只记录在 `provider_internal_scores`，不作为 OCR 分数，不参与决策 |
| 真实盲测准确率 | **未验证** | 缺少完整人工标准答案与账号计费/远端数据策略确认，未宣称准确率 |
| 历史 Fixture 内容仍存在于公开 Git 历史（818ae52 及合并提交） | **待用户授权处理** | Bundle 已备份，当前树已安全替换；重写公开历史与强制推送需用户明确授权，本轮未执行 |
| GitHub 缓存/制品/克隆副本中可能残留旧 Fixture | **待清理** | 需按 §3 方案联系 GitHub 清理并通知克隆者；不在本地可控范围 |
| PR #2 正式 GitHub Review | **待另一账号完成** | 当前连接账号为 PR 作者，GitHub 不允许对自身 PR 提交 `REQUEST_CHANGES`；本轮定点修复（`85dd7ac`）已推送并等待再次独立 Review，PR #2 保持 Open、未合并 `main` |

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
   - 复查文档更新：`f6bce41` — 记录 sanitiser 3.0.0 与最新实测结果
   - 复查：拒绝 `$` 前缀未知键：`82802b0` — `fix(P0): reject unknown dollar-prefixed fixture keys`
   - 本轮定点修复：`85dd7ac` — `fix(P0/P1): 补齐布尔/null 脱敏、枚举语义校验、ZIP 重复成员与 DPI/证据链路`（sanitiser 4.0.0）
   - 本次文档更新：后续文档提交（见分支 `git log -1`）
9. 测试运行结果（见 §4）。
10. 未解决问题清单（见 §5）。

## 7. 第二轮专项整改（Review 基线 `9a2b84d`）

本轮针对第二轮 Review 缺口完成 P0-1、P0-2、P1-1、P1-2、P1-3、P1-4、P2-1 整改；执行前复核 PR #2 仍为 Open、Head 仍为 `9a2b84d016140fa5d94990d8dd7158cd635e1098`（与任务基线一致，无外部新增提交）。

| 编号 | 问题 | 整改结果与代码位置 |
|---|---|---|
| P0-1 | Fixture JSON 重复键 | 已修复。`tests/fixtures/providers/build_fixtures.py` 新增统一严格解析器 `parse_json_strict()`：`object_pairs_hook` 在构造字典前拒绝任意嵌套层重复键，`parse_constant` 拒绝 `NaN`/`Infinity`/`-Infinity`，`parse_float`/`parse_int` 拒绝溢出为非有限数的数字；JSONL 逐行与 ZIP 内 JSON 走同一解析器，错误信息包含文件/成员/行号与字段路径；禁止后值覆盖前值 |
| P0-2 | ZIP 元数据扫描 | 已修复。扫描器检查 `archive.comment`、每个 `ZipInfo.comment`、每个 `ZipInfo.extra`，未明确许可的非空元数据一律拒绝并报告成员名；MinerU 构建器使用新的 `ZipInfo` 写出，不复制源 ZIP 任何注释或 extra 元数据；最终 ZIP 逐成员扫描 |
| P1-1 | 非有限数字脱敏 | 已修复（sanitiser 5.0.0）。脱敏器在字段白名单判断前拦截非有限数字并替换为有限 `0.0`/`0`；扫描器先以 `math.isfinite()` 判定数字，不再因字段位于 `_NUMBER_KEYS` 而放行；解析器拒绝非标准常量与 `1e999` 溢出浮点；覆盖顶层数字、合法数字字段、bbox、score、嵌套对象、JSONL 与 ZIP 内 JSON |
| P1-2 | Canonical Document 标准 JSON | 已修复。`regions/models.py::provider_bbox_dict()` 对非有限坐标不清零、不裁剪，输出 `coordinates: []` 与 `coordinates_status: "invalid_non_finite"`；`utils.py` 新增 `loads_strict_json`/`dumps_strict_json`/`json_safe_value`；`engine.py` 的 Canonical Document 与 Manifest 序列化固定 `allow_nan=False` 并二次严格解析，出现非有限数字即明确失败且不写出正式产物；`validation.py`、`output.py`、发布恢复校验改为严格读取；Paddle/MinerU 诊断字段经 `json_safe_value` 处理。新增完整生产流程测试（PaddleOCR 与 MinerU 返回 NaN/Infinity/-Infinity）：原始证据保留且 SHA-256 不变、Region `alignment_status="unverified"`、`bbox is None`、Canonical Document 可被严格 JSON 解析且无 NaN/Infinity 字面量 |
| P1-3 | MinerU `_load_layout()` 页面尺寸可信度 | 已修复。`adapters/mineru_v4.py` 新增 `_parse_page_size()`：仅接受两个有限正数（排除 bool/非数字字符串/NaN/Infinity/零/负数）。当前页提供无效 `page_size` 时明确告警、设置 `geometry_conflict` 与 `layout_page_size_status="invalid"`，不回落默认页面尺寸，依赖该尺寸的坐标全部标记 `unverified`；原始 Provider 数据保留。测试覆盖 11 种非法值与正常尺寸、CropBox、旋转页面（均保持 verified，无退步） |
| P1-4 | Provider Index 自动恢复 | 已修复。`evidence.py` 新增 `load_provider_index_for_run()` 并接入 `engine.py` 每页流程；恢复仅接受来自 Document Assets 的可信原始 Provider 记录，校验 `asset_id == path`、Provider 名、`provider/<provider>/page-NNNN[-hash].(json|jsonl|zip)` 规范路径、无符号链接/穿越、文件存在、SHA-256 与字节数匹配、无未注册磁盘文件；成功写回 `recovery` 记录，失败抛出明确 `ProviderEvidenceError`；不使用 `load_provider_index(strict=False)` 忽略损坏。新增基于真实 `run_document()` 的场景 A–E 集成测试 |
| P2-1 | Engine 重复几何计算 | 已修复。`engine.py` 每页仅构建一次 `geometry_context`、仅调用一次 `assess_page_geometry()`，删除重复的 `verify_page_geometry()` 调用与重复 `page_record["page_geometry"]` 赋值，输出结构与计算结果不变；新增调用次数断言测试 |

### 7.1 本轮验证

| 检查项 | Python 3.12（本分支） | Python 3.11（独立临时环境） |
|---|---|---|
| `ruff check src tests` | All checks passed | All checks passed |
| 完整 `pytest -q` | **315 passed, 11 skipped** | **315 passed, 11 skipped** |
| Fixture 完整性（`-k sha256`） | 1 passed | 1 passed |
| Fixture 重建字节对照（本地 `audit/v1.1-p0`） | 三个 Fixture 与 `fixtures.json` 均逐字节一致 | — |
| Schema 校验（`document.sample.json`、`correction_example.json`） | valid / valid | — |
| 构建分发包 | sdist + wheel 成功（1.1.0） | — |

11 项 skip 均为依赖私有 `audit/` 的历史可选回放，本轮新增对抗测试全部执行且未使用 `skip`。生产 Fixture 语义内容未修改，三个 Fixture 的 SHA-256 保持 `1ebec7cc…`、`e8e135ee…`、`81e917b9…` 不变，仅 `sanitiser_version` 标识升级为 `5.0.0`。未修改 `main`，未合并 PR #2。
