# PDF Recognition Engine V1.1 — 路由规范（P0.1 修订）

- 版本：V1.1.0 / P0.1 修订
- 依据：`audit/v1.1-p0/V1.1_PROVIDER_OUTPUT_AUDIT.md`
- 页面级路由规则：以 `docs/03_ROUTING_RULES.md` 为准；代码版本 `ROUTING_RULES_VERSION=1.3.0`。合格原生文字页仅在复杂度达到 60 时升级到 MinerU。

## 1. 页面路由（不变）

| 页面类型 | 首选路由 |
|---|---|
| 原生文字页 | `native_pdf` |
| 普通扫描文字页 | `paddle_text_ocr`（模型 `PP-OCRv6`，`task_type=text_ocr`） |
| 简单表格/表单页 | `paddle_structure`（模型 `PP-StructureV3`，`task_type=document_structure`） |
| 复杂表格/多栏/公式密集/图文混排 | `mineru_vlm`（Cloud API v4，`model_version=vlm`） |
| 独立图片 | 预检后进入 OCR 路由 |

## 2. 校准入口（P0.1 修正）

| 解析来源 | 实际 Region 来源 | 校准策略 |
|---|---|---|
| `native_pdf` | 原生文字层 | 只做确定性规范化与质量检查，默认不做语义纠错 |
| `paddle_text_ocr` | `ocrResults[0].prunedResult`：`rec_texts/rec_scores/rec_polys` | 行级 Region；用 `rec_scores` 定位疑点；检测分数缺失写 `null/not_provided` |
| `paddle_structure` | `layoutParsingResults[0].prunedResult`：`parsing_res_list`（块）+ `overall_ocr_res`（行）+ `formula_res_list` | 行级 Region 做文本纠错；block 级用于结构与阅读顺序；表格 `table_res_list` 出现后才启用单元格 Region（否则标 `NOT_VERIFIED`） |
| `mineru_vlm` | ZIP 内 `content_list_v2.json`（按页数组）+ `layout.json`（pt 几何/span） | Block 级 Region；无识别分数（`score_status=not_provided`），不因缺分拒绝；**不得**用 `model.json.score` 作为识别分数 |
| MinerU 局部精细校准 | 对 Block crop 二次调用 Paddle（`PP-StructureV3`/`PP-OCRv6`） | 独立 Region，保留双 Provider provenance，不覆盖 MinerU 输出 |
| 来源未知 | — | `provider_stage=unknown`，禁止自动接受语义修改 |

## 3. 候选生成输入（按实测字段）

1. 落盘原始 payload（JSONL/ZIP）+ SHA-256。
2. Adapter 提取 `TextRegion[]`、`provider_text`，形成行/块级 Region。
3. Paddle：`rec_scores` 低分 + 异常字符 + 词典 + 跨 Provider 差异 → 候选。
4. MinerU：无识别分数，用异常字符、词典、公式/数字/英文混排规则、与 Paddle 对照结果 → 候选；**不得把“无分数”当低置信度**。
5. CSC/CTC/LLM 只输出局部候选 + `basis_field` + Unicode 偏移。
6. Diff Validator 校验 `basis_text[start:end] == original`。
7. Region Resolver 定位到行（Paddle）或块（MinerU）。

`provider_internal_scores`（Paddle `layout_det_res.score`、MinerU `model.json.score`）不进入候选路由。

## 4. 坐标帧路由（P0.1 明确）

| Provider | 裁剪帧 | 换算 |
|---|---|---|
| Paddle（本次实测未启用方向/矫正） | `ocr_input_image`（= 本地 200 DPI 渲染页，`dataInfo == 渲染像素`） | `rec_polys/rec_boxes/block_bbox` 直接使用像素坐标 |
| Paddle 若启用方向/矫正 | `ocr_input_image` 或 `rectified_page` | 无可靠逆变换时只在矫正图 crop，不得描述为原始 PDF 页坐标 |
| MinerU `content_list` | `source_page` | `px = bbox/1000 × render_px`；用 `layout.json page_size` 校验 |
| MinerU `layout.json` | `source_page` | `px = pt × dpi/72` |
| MinerU `model.json` | 不生成 crop | 0–1 坐标，仅归档；语义未验证 |

- 不同 `coordinate_frame` / `coordinate_system` 禁止合并 bbox。
- 坐标换算失败、bbox 越界/NaN/反向 → 候选 `pending`，禁止自动接受。

## 5. 视觉核验路由

- Paddle：优先 `rec_polys` 行级 crop（同一 `ocr_input_image` 帧，附 `source_asset_id`、`image_width/height`）。
- MinerU：`content_list` 块级 crop（`source_page` 帧，附 `page_width_pt/height_pt`）；块过大时可选二次 Paddle 行级识别，二次结果作为独立 Region 记录 `crop_sha256`、原块 bbox、Provider/model。
- 视觉核验状态：`not_run / candidate_supported / original_supported / other_text_supported / unreadable / inconclusive`（不变）。

## 6. 风险与决策（P0.1 补充）

- R0 规范化自动应用并留痕；R1 需图像支持且盲测达标；R2 默认人工复核；R3 禁止自动语义修改。
- 分数缺失（MinerU 常态、Paddle 检测分数）≠ 0，也不作为拒绝依据。
- **新增禁止项**：
  - 禁止用 Paddle `layout_det_res.boxes[].score` 充当文本识别/检测分数。
  - 禁止用 MinerU `model.json.score` 充当 `recognition_score` 或自动接受依据。
  - 禁止在 `NOT_VERIFIED` 状态下对表格单元格自动纠错写回。

## 7. 调用预算（不变）

每 Block 最多 1 次主文本纠错模型；每候选最多 1 次视觉核验；MinerU Block 仅在定位精度不足时触发二次 Paddle，每候选区域最多 1 次；不得无限重试。

## 8. 路由日志（P0.1 增量字段）

记录：Provider/api_version/model；`provider_stage`；原始 payload asset_id + sha256；Region 粒度/bbox/坐标系/坐标帧；`recognition_score`/`detection_score`/`score_status`/`source_fields`；Paddle 阈值（`text_rec_score_thresh`、`box_thresh` 等）；MinerU `layout.json` 版本（`_version_name/_backend/_effort`）与页面尺寸；`model.json` 内部 score 标记 `not_verified`；二次 OCR 触发原因与 crop hash；视觉核验状态；决策与耗时。
