# PDF Recognition Engine V1.1 — P1.1–P1.5 验收清单

- 验收对象：V1.1 P1.1（原始证据层）→ P1.2（统一区域/坐标模型）→ P1.3（Paddle Adapter）→ P1.4（MinerU Adapter）→ P1.5（V1.1 Schema 与主链路接入）
- 依据：`docs/v1.1/P0.1_TECHNICAL_CONTRACT_REVISION.md`、`audit/v1.1-p0/V1.1_PROVIDER_OUTPUT_AUDIT.md`、`docs/v1.1/06_TEST_ACCEPTANCE.md`
- 实现说明：`docs/v1.1/P1.5_MAINLINE_INTEGRATION_NOTES.md`
- 状态：已实现，待独立验收（未推送 GitHub、未合并 main；本轮整改分支 `remediation/p1.6-p1.8`，基线 commit `aa03393`）
- 整改报告（P1.6–P1.8 与 P2 工程修复）：`docs/v1.1/P1.6_P1.8_REMEDIATION_REPORT.md`
- 用法：逐条核对，在「验收」列勾选 `- [ ]` 并填写结论；任何红线项（§0）不通过即整体退回。

## 验收总览

| 阶段 | 内容 | 实现方自检 | 验收 |
|---|---|---|---|
| P1.1 | 原始证据层（原始 payload 落盘 + SHA-256 + `provider/index.json`） | 通过（5 项测试 + 真实运行） | [ ] 通过 / [ ] 退回 |
| P1.2 | 统一区域与坐标模型（`PageContext`/`TextRegion`/`AdapterResult`/坐标换算） | 通过（被各 Adapter 测试与真实回放覆盖） | [ ] 通过 / [ ] 退回 |
| P1.3 | Paddle AI Studio jobs API v2 Adapter（OCRv6 + StructureV3） | 通过（13 项测试 + 真实响应回放） | [ ] 通过 / [ ] 退回 |
| P1.4 | MinerU Cloud API v4 Adapter（content_list_v2 + layout 交叉校验） | 通过（15 项测试 + 真实响应回放） | [ ] 通过 / [ ] 退回 |
| P1.5 | V1.1 Schema、校验分发与主链路接入 | 通过（11 项测试 + 真实 6 页端到端） | [ ] 通过 / [ ] 退回 |

---

## 0. 红线约束（任一项不满足即不通过）

- [ ] **R-01 未推送 GitHub、未合并 main**：工作区未产生推送/合并动作，分支状态与验收前一致。（本轮整改在 `remediation/p1.6-p1.8` 分支进行，`main` 与 `origin/main` 仍停在 `aa03393`）
- [ ] **R-02 未覆盖用户未提交的修改**：仅新增/修改 P1.1–P1.5 范围内的文件；既有 V1.0 业务行为无退化。
- [ ] **R-03 未修改生产 API / 未更换 Provider**：仍使用项目既有的 Paddle AI Studio jobs API v2 与 MinerU Cloud API v4。
- [ ] **R-04 表格单元格定位保持 NOT_VERIFIED**：Paddle `table_res_list` / MinerU table 块均不生成 cell bbox，输出 `NOT_VERIFIED` 标记与警告，未宣称支持。
- [ ] **R-05 无伪造分数/坐标**：缺失的分数写 `null`（不写 0），非法/越界/跨帧 bbox 不猜测、不换算硬凑。
- [ ] **R-06 内部判定分不进入 OCR 分数**：Paddle `layout_det_res.boxes[].score`、MinerU `*_model.json.score` 只进 `provider_internal_scores`。
- [ ] **R-07 未使用 Mock 冒充真实调用**：真实回放测试读取 `audit/v1.1-p0/` 的真实原始响应；端到端证据为真实网络调用产物。

---

## 1. 一键复现命令（验收方执行）

```bash
cd PDF-Recognition-Engine

# 1) 静态检查
ruff check src tests

# 2) 全量测试（106 项；基线 57）
.venv/bin/python -m pytest -q --basetemp=/tmp/pdf_engine_pytest_run

# 3) 真实证据回放测试（依赖 audit/v1.1-p0/page_manifest.json，缺失时自动 skip）
.venv/bin/python -m pytest -q --basetemp=/tmp/pdf_engine_pytest_run tests/unit/test_real_provider_outputs.py

# 4) 真实产物 Schema 校验
.venv/bin/python -m pdf_recognition_engine.cli validate output/p1.5-live/doc_ddc9c30eb7b2e4240333/document.json

# 5) 原始证据 SHA-256 复核（P0 审计包）
cd audit/v1.1-p0 && shasum -a 256 -c SHA256SUMS.txt
```

期望结果：

| 命令 | 期望 | 实现方实测（2026-12-31） |
|---|---|---|
| `ruff check src tests` | `All checks passed!` | 通过 |
| 全量 pytest | `106 passed` | 106 passed |
| 真实回放 | `5 passed` | 5 passed |
| `validate` | 退出码 0、`valid` | 0 错误 |
| `shasum -c` | 全部 `OK` | 全部 OK |

---

## 2. P1.1 原始证据层

**模块**：`src/pdf_recognition_engine/evidence.py`；接入点 `providers/paddle.py`、`providers/mineru.py`、`providers/base.py`、`engine.py`

**自动验证**：`tests/unit/test_evidence_archive.py`（5 项）+ `test_engine_v11_pipeline.py` 中真实链路断言

- [ ] **A-01** 原始响应在任何解析之前落盘：`output/doc_<hash>/provider/<provider>/page-000N.<jsonl|zip>`。
- [ ] **A-02** 落盘文件字节与响应字节一致，SHA-256 等于 `ProviderResult.raw_response_sha256` 与 `adapter_metadata.raw_payload_sha256`。
- [ ] **A-03** `provider/index.json` 含 `index_version` 与 `entries[]`（`asset_id/type/kind/path/sha256/bytes/page_number/provider/api_version/model/task_type/archived_at`）。
- [ ] **A-04** 重跑内容相同：复用同一文件，`archived_at` 保持不变，不重复登记。
- [ ] **A-05** 重跑内容不同：写 `page-000N-<digest12>.<suffix>`，旧证据文件与旧 entry 保留，不覆盖。
- [ ] **A-06** 无 `document_dir`（如单测直接调 `parse_page` 未提供目录）时：不崩溃，返回 warning。
- [ ] **A-07** 非法 `asset_type` 拒绝（抛错），不会写入未登记的资产类型。
- [ ] **A-08** 原始响应已登记进 `document.json` 的 `assets[]`（`type=provider_raw_json|provider_raw_zip`）与 `manifest.json` 的 `artifacts.assets`。
- [ ] **A-09** V1.0 Schema 仅新增 asset `kind` 枚举 `provider_raw_json`/`provider_raw_zip`，其余不变。

## 3. P1.2 统一区域与坐标模型

**模块**：`src/pdf_recognition_engine/regions/models.py`、`regions/coords.py`、`adapters/base.py`、`adapters/markdown_blocks.py`

- [ ] **B-01** `TextRegion` 输出字段完备：`region_id/page_number/page_number_source/provider/provider_stage/granularity/text/score_status/bbox/provider_bbox/provider_version/api_version/model/recognition_score/detection_score/source_fields/provider_internal_scores/source_asset_id/provider_payload_asset_id/alignment_status`。
- [ ] **B-02** `bbox` 恒为内部统一坐标（`pixel_top_left` + `coordinate_frame`）；`provider_bbox` 保留原始坐标值与原始坐标系（含 `source_field`、页面/图像尺寸）。
- [ ] **B-03** 枚举受控：`coordinate_system` 含 `normalized_0_1000`；`coordinate_frame` 含 `source_page/ocr_input_image/rectified_page/provider_rendered_page/unknown`；`score_status` 含 `available/partially_available/not_provided/not_applicable`。
- [ ] **B-04** 多边形取外接 xyxy；像素↔PDF point 换算考虑页面 `rotation`；`normalized_to_pixels` 按图像实际尺寸换算。
- [ ] **B-05** 非法 bbox（越界、NaN、退化点、反向矩形）被拒绝：Region `bbox=null`、`alignment_status=unverified`、保留 `provider_bbox`。
- [ ] **B-06** 跨坐标帧/跨系统换算不合并，抛 `CoordinateError` 或标记 `coordinate_unverified`。
- [ ] **B-07** `AdapterResult` 携带 `provider_stage/raw_text/provider_text/regions/blocks/provider_config/provider_internal_scores/extra/warnings/status` 与原始 payload 指纹（`raw_payload_asset_id/sha256/bytes`）。
- [ ] **B-08** `markdown_blocks` 迁移后行为不变（`test_provider_normalization.py` 13 项通过）。

## 4. P1.3 Paddle Adapter（AI Studio jobs API v2）

**模块**：`src/pdf_recognition_engine/adapters/paddle_v2.py`；`providers/paddle.py` 为薄封装
**自动验证**：`tests/unit/test_paddle_v2_adapter.py`（13 项）

- [ ] **C-01 OCRv6 行级**：`record.result.ocrResults[0].prunedResult` 的 `rec_texts/rec_scores/rec_polys/rec_boxes` 生成行级 Region（`granularity=line`、`provider_stage=raw_ocr`），并保留原始 `provider_bbox`（`rec_polys`）。
- [ ] **C-02 分数语义**：`recognition_score = rec_scores[i]`；无 `dt_scores` 时 `detection_score=null`、`score_status=partially_available`；不写 0、不伪造检测分。
- [ ] **C-03 数组长度不一致**（texts/scores/polys 不齐）：Region `alignment_status=unverified`、对应分数置 `null`，不猜测配对。
- [ ] **C-04 `provider_config`**：`text_rec_score_thresh`、`text_det_params`、`model_settings` 原样保留。
- [ ] **C-05 StructureV3 块级**：`parsing_res_list[].block_bbox` → block 级 Region（`granularity=block`）且成为 canonical block；`overall_ocr_res` → 行级 Region；`formula_res_list` → 公式 Region（不变成 block）。
- [ ] **C-06 去重**：`overall_ocr_res` 存在时跳过顶层 `ocrResults`（同一份 54 行不重复登记）。
- [ ] **C-07 内部判定分隔离**：`layout_det_res.boxes[].score` 仅写 `provider_internal_scores.layout_classification_score`（`status=not_verified_as_ocr_score`），`recognition_score/detection_score` 不受影响。
- [ ] **C-08 表格红线**：`table_res_list` 出现时 `extra.table_res_list_present=true`、`table_cells_status=not_verified` + 警告；table 块 `cells=[]` 并带 `NOT_VERIFIED` warning；不生成 cell Region。
- [ ] **C-09 尺寸不符**：`dataInfo.width/height` 与渲染像素不一致时给出 warning；Region 保留 `ocr_input_image` 帧，block 的 page-point `bbox=null`。
- [ ] **C-10 回退路径**：无 `prunedResult` 时回退 markdown 解析，markdown/figure Region `alignment_status=unverified`、`bbox=null`。
- [ ] **C-11 错误处理**：非法 JSONL 抛 `ProviderError`，不静默产出空结果。
- [ ] **C-12 V1.0 兼容**：`normalize_paddle_jsonl` 签名与返回 `(blocks, warnings)` 不变。
- [ ] **C-13 真实回放**：6 页 OCRv6 行 Region 与真实 `rec_texts/rec_scores` 逐页对齐；StructureV3 第 1 页 54 行 + 22 块 + 11 公式，块 bbox 落在页面范围内（`test_real_provider_outputs.py::test_real_paddle_*`）。

## 5. P1.4 MinerU Adapter（Cloud API v4）

**模块**：`src/pdf_recognition_engine/adapters/mineru_v4.py`、`mineru_middle.py`；`providers/mineru.py`
**自动验证**：`tests/unit/test_mineru_v4_adapter.py`（15 项）

- [ ] **D-01 不依赖 `middle_json.json`**：ZIP 中不存在时正常完成；`extra.middle_json_present=false`。
- [ ] **D-02 页号映射**：`content_list_v2.json` 按页数组下标 → 1-based 页号（`page_number_source=page_array_index`）；`content_list.json` 按 `page_idx == page_number-1` 过滤（`provider_page_idx`）；单页上传 → `caller_assigned`。
- [ ] **D-03 双版本交叉校验**：v1/v2 项数不一致时 warning + `extra.content_list_cross_check.status=mismatch`；一致时 `match`。
- [ ] **D-04 坐标**：`provider_bbox.coordinate_system=normalized_0_1000`（保留 0–1000 原值）；内部 bbox = `v/1000 × render_px`；`layout.json` 的 `page_size`（pt）入页面几何，与渲染尺寸不符时 warning。
- [ ] **D-05 文本分层**：`provider_stage=postprocessed_parser_output`、`raw_ocr_text` 不可用；`recognition_score/detection_score=null`、`score_status=not_provided`。
- [ ] **D-06 `*_model.json.score` 隔离**：仅进 `provider_internal_scores.model_json_score`（`status=not_verified`，附 `source_field/coordinate_system/items`）。
- [ ] **D-07 表格红线**：table 块 `cell_geometry_status=not_verified` + `NOT_VERIFIED` 警告，不生成 cell bbox。
- [ ] **D-08 资产关联**：`images/*` 下载保存为 `assets/pNNNN_<digest16>.<suffix>`（`kind/type=figure`）并通过 `asset_path_map` 关联到块/Region。
- [ ] **D-09 回退路径**：无结构化 content_list 时回退 `full.md`，Region `alignment_status=unverified`。
- [ ] **D-10 ZIP 安全限制**：成员数 ≤2000、总解压 ≤512MiB、单文件 ≤128MiB、压缩率 ≤100；非法 ZIP 抛 `ProviderError`。
- [ ] **D-11 `MinerUMiddleJsonAdapter`（可选，主链未启用）**：仅接受 `schema=docvortex.middle` + `schema_version=2.1`；block 级 `normalized_0_1`；`extensions.mineru_source_transforms` 矩阵逆变换；table 不声称单元格；非法/不支持 schema 抛错。
- [ ] **D-12 V1.0 兼容**：`normalize_mineru_zip` 签名与返回不变。
- [ ] **D-13 真实回放**：6 页 v2 逐页项数 == Region 数（24/9/18/18/21/7）；v1↔layout pt 交叉校验误差 ≤2pt（**点坐标单位**；归一化 0–1000 单位的容差为 ≤1，见 `06_TEST_ACCEPTANCE.md` §2 注）；单页 PNG 上传页号正确（`test_real_provider_outputs.py::test_real_mineru_*`）。

## 6. P1.5 V1.1 Schema 与主链路接入

**模块**：`schemas/document.v1.1.schema.json`（与 `docs/v1.1/schemas/document.schema.json` 同步）、`validation.py`、`output.py`、`engine.py`、`providers/base.py`
**自动验证**：`tests/unit/test_v11_schema.py`（5 项）、`test_engine_v11_pipeline.py`（6 项）

- [ ] **E-01 Schema 元校验**：两份 V1.1 Schema 通过 Draft 2020-12 元校验且内容一致；V1.0 `schemas/document.schema.json` 保持 1.0.0 未改。
- [ ] **E-02 Schema 修复到位**：`$defs.bbox` 存在（4 number 或 null）；block `bbox` 可空；`text` 可空（table/figure）；`quality.text_layer_quality` 为 `number|null` [0,1]；`recognition.confidence` 可空。
- [ ] **E-03 设计包样例**：`examples/correction_example.json` 在 V1.1 下 0 错误；V1.0 样例在 V1.1 下仅 `schema_version` 报错。
- [ ] **E-04 校验分发**：`validate_document` 按 `schema_version` 自动选 V1.0/V1.1（支持显式覆盖与自定义路径）；`pdf-engine validate` 同样生效。
- [ ] **E-05 V1.1 输出**：新文档 `schema_version=1.1.0`；页面含 `regions/render_dpi/source_page_asset_id/ocr_input_asset_id/source_transform_status`。
- [ ] **E-06 页面渲染图登记**：`assets/page-000N.png` 持久化；OCR 路由 `type=ocr_input_image`，纯原生路由 `type=source_page_render`；页面记录与 Region `source_asset_id` 指向它。
- [ ] **E-07 块字段**：block 含 `recognition`（`provider/provider_stage/source_kind/provider_text/raw_text_available/recognition_score/detection_score/score_status/confidence`）、`provider_bbox`、`source_fields`、`alignment_status`、`confidence`；`source_region` 为完整 `textRegion` 对象（与 `pages[].regions` 同构）。
- [ ] **E-08 attempt 元数据**：`processing_attempts[]` 含 `adapter`（`adapter_name/adapter_version/provider_version/api_version/model/provider_stage/page_number_source/raw_payload_*` 等）与 `region_count`；`manifest.json` 含 `manifest_version=1.1.0`、`schema_version`、`adapters[]`。
- [ ] **E-09 缓存指纹**：路由签名/页面缓存指纹纳入 Adapter 版本，Adapter 升级不会错误复用旧结果。
- [ ] **E-10 端到端（真实）**：6 页扫描 PDF 走 MinerU 真实 API，6 页 `completed`，V1.1 校验 0 错误，`regions` 数与 blocks 一致（24/9/18/18/21/7），`provider_raw_zip`×6 + `ocr_input_image`×6 + `figure`×15，SHA-256 全部一致；证据位于 `output/p1.5-live/doc_ddc9c30eb7b2e4240333/`。
- [ ] **E-11 Paddle 真实 Provider**：第 1 页 OCRv6 `parse_page` 35 blocks / 35 regions，`recognition_score≈0.974`、`detection_score=null`、`score_status=partially_available`、`provider_stage=raw_ocr`，原始 JSONL 归档 SHA-256 一致。

## 7. V1.0 回归与兼容

- [ ] **F-01** 既有测试全部保持通过（基线 57 项，含 `test_engine_routing.py`、`test_provider_normalization.py`、`test_stability.py`、`test_ingestion_preflight.py`、`test_markdown_security.py`、`test_net_safety.py`、`test_p0_config.py`）。
- [ ] **F-02** **注意**：`output.py` 默认导出版本升为 `1.1.0`（V1.1 契约变更点，非退化）；V1.0 文档读取仍兼容（`test_engine_v11_pipeline.py::test_v10_document_reading_compatibility_remains`）；如需旧版输出可用 `schema_version=1.0.0` 校验。
- [ ] **F-03** 既有真实输出（V1.0 产物，`output/doc_*` 旧目录）读取与 markdown 渲染不报错。
- [ ] **F-04** `normalize_paddle_jsonl` / `normalize_mineru_zip` 薄封装行为与签名不变；既有调用方无感知。
- [ ] **F-05** markdown 仅由 JSON 渲染，正文与 `blocks[].text/final_text` 一致。

## 8. NOT_VERIFIED 清单（检查项：不得提前宣称支持）

| 项 | 当前状态 | 验收检查 |
|---|---|---|
| Paddle 表格单元格定位 | NOT_VERIFIED | [ ] 确认所有路径 cells 为空 + 警告，无 cell Region |
| MinerU 表格单元格定位 | NOT_VERIFIED | [ ] 确认 `cell_geometry_status=not_verified`，无 cell bbox |
| MinerU `model.json.score` 语义 | NOT_VERIFIED | [ ] 确认仅 `provider_internal_scores`，`status=not_verified` |
| Paddle 签名 URL 长期可访问性 | NOT_VERIFIED | [ ] 确认资产引用指向本地页图，不依赖签名 URL |
| `MinerUMiddleJsonAdapter` | 未启用（可选入口） | [ ] 确认主链路不会调用，仅本地样本可用 |

## 9. 遗留风险与后续项（不阻塞本次验收，但需登记）

- [ ] **G-01** `output.py` 默认输出 1.1.0 属对外契约变更。该版本号现已由 `src/pdf_recognition_engine/version.py` 统一声明（`SCHEMA_VERSION`），并由 `tests/unit/test_version_contract.py` 守护；发布说明/README 的版本同步仍待补。
- [ ] **G-02** 更正：`main` 并非「尚无任何提交」，当前为 3 个提交，`aa03393` 与 `origin/main` 同点。本轮整改在 `remediation/p1.6-p1.8` 分支进行，未推送、未合并 main；提交/合并策略由项目负责人决定。
- [ ] **G-03** Paddle 真实端到端目前只验证到第 1 页 `parse_page`；6 页全链路真实运行待验收方在凭证可用时补跑。
- [ ] **G-04** 表格单元格定位、有效含表格授权样本补测列入下一阶段（见 `06_TEST_ACCEPTANCE.md` §6）。
- [ ] **G-05** 真实回放测试在缺少 `audit/v1.1-p0/page_manifest.json` 时自动 skip。审计包按红线不入库（`.gitignore` 含 `/audit/`），CI 以 `tests/fixtures/providers/` 下的**脱敏 fixture 强制回放**为准（不得 skip）；私有审计回放为可选补充，不作为 CI 通过条件。

## 10. 验收签署

| 项 | 结论 |
|---|---|
| 验收人 | |
| 验收日期 | |
| 总体结论 | [ ] 通过　[ ] 有条件通过（问题：____）　[ ] 退回 |
| 备注 | |

---

## 附：P1.1–P1.5 产物索引

| 产物 | 路径 |
|---|---|
| 原始证据层 | `src/pdf_recognition_engine/evidence.py` |
| 统一模型/坐标 | `src/pdf_recognition_engine/regions/models.py`、`regions/coords.py` |
| Paddle Adapter | `src/pdf_recognition_engine/adapters/paddle_v2.py` |
| MinerU Adapter | `src/pdf_recognition_engine/adapters/mineru_v4.py`、`mineru_middle.py` |
| 公共 markdown 块 | `src/pdf_recognition_engine/adapters/markdown_blocks.py` |
| V1.1 Schema | `schemas/document.v1.1.schema.json`、`docs/v1.1/schemas/document.schema.json` |
| 校验/输出/主链 | `src/pdf_recognition_engine/validation.py`、`output.py`、`engine.py` |
| P0 真实审计包 | `audit/v1.1-p0/`（含 `V1.1_PROVIDER_OUTPUT_AUDIT.md`、`provider_field_matrix.json`、坐标叠加图、`SHA256SUMS.txt`） |
| P1.5 真实端到端证据 | `output/p1.5-live/doc_ddc9c30eb7b2e4240333/`（含 `document.json`、`manifest.json`、`provider/index.json`、`assets/`） |
| 测试 | `tests/unit/test_evidence_archive.py`、`test_paddle_v2_adapter.py`、`test_mineru_v4_adapter.py`、`test_real_provider_outputs.py`、`test_v11_schema.py`、`test_engine_v11_pipeline.py` |
