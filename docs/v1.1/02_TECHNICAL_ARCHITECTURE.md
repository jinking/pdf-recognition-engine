# PDF Recognition Engine V1.1 — 技术架构（P0.1 修订）

- 版本：V1.1.0 / P0.1 修订
- 依据：`audit/v1.1-p0/V1.1_PROVIDER_OUTPUT_AUDIT.md`、`docs/v1.1/P0.1_TECHNICAL_CONTRACT_REVISION.md`
- 不变：V1.0 主链（输入校验→预检→页面路由→Provider→规范化→JSON→Markdown）

## 1. 主链（P0.1）

```text
PDF/Image → Ingest/Render → Preflight → Page Router
  → Provider(raw) → Raw Payload Archive(落盘+sha256)
  → Adapter (PaddleAIStudioJobsV2Adapter | MinerUCloudV4Adapter | MinerUMiddleJsonAdapter可选)
  → TextRegion[] + Blocks → Text Normalizer → Candidate Detector
  → Correction Provider → Diff Validator → Region Resolver
  → Crop/Visual Verification → Correction Policy → Correction Ledger
  → Document JSON → Markdown
```

关键顺序：**先落盘原始 payload，再由 Adapter 解析**；禁止“解析后丢弃原文字节”。

## 2. 文件放置（在现有仓库结构上增量，不机械照搬设计包）

现有包名为 `src/pdf_recognition_engine/`（设计包写的 `src/pdf_recognition/` 不适用）。建议增量：

```text
src/pdf_recognition_engine/
├── providers/
│   ├── base.py            # PageInput/ProviderResult 扩展：raw_payload 路径与状态
│   ├── paddle.py           # → 包装 PaddleAIStudioJobsV2Adapter
│   ├── mineru.py           # → 包装 MinerUCloudV4Adapter
│   └── mineru_middle.py    # MinerUMiddleJsonAdapter（可选）
├── regions/                # models.py(TextRegion), coords.py(坐标系换算)
├── correction/             # normalizer/detector/diff_validator/region_resolver/policy/ledger/review_queue
└── verification/           # protocols.py, providers/vision_api_adapter.py
```

## 3. Adapter 契约（摘要，详见 P0.1 修订 §2）

### 3.1 PaddleAIStudioJobsV2Adapter

- 读取完整 JSONL（本次实测每页 1 行）。
- `result.ocrResults[].prunedResult` → 行级 Region：`rec_texts[i]` / `rec_scores[i]` / `rec_polys[i]`（长度必须相等，否则 `alignment_status=unverified`）。
- `result.layoutParsingResults[].prunedResult`（PP-StructureV3）→ `parsing_res_list` 块、`overall_ocr_res` 行、`formula_res_list` 公式。
- `detection_score=null`、`score_status=partially_available`（识别分存在、检测分缺失）；实测无 `dt_scores`。
- `provider_config` 记录 `text_rec_score_thresh`、`text_det_params{box_thresh,thresh,limit_side_len,...}`、`model_settings`。
- `dt_polys` 仅作为检测框保留，不生成识别行。
- 页号由调用方传入。

### 3.2 MinerUCloudV4Adapter

- 读取完整结果 ZIP；**不假设含 `middle_json.json`**（实测无）。
- 优先 `content_list_v2.json`（按页数组，页号=下标+1）+ `layout.json`（`page_size` pt、block/line/span bbox）。
- `content_list.json`（`page_idx` 0-based）用于交叉校验。
- bbox 原始值保留为 `normalized_0_1000`（`provider_bbox`）；内部统一为 `pixel_top_left/source_page`：`px = value/1000 * render_px`。
- `model.json` 只读归档：`score` 仅入 `provider_internal_scores`（`status=not_verified`），不作为 `recognition_score`。
- `provider_stage=postprocessed_parser_output`；`raw_ocr_text` 缺失。

### 3.3 MinerUMiddleJsonAdapter（可选）

仅接本地 MinerU 4.5.6 `middle_json.json`（schema `docvortex.middle` v2.1）：block 级、`normalized_0_1`、分数缺失 `not_provided`、支持 `mineru_source_transforms` 逆变换。当前云端链路不启用。

## 4. 原始响应归档

```text
output/doc_<sha256-prefix>/
├── document.json
├── document.md
├── manifest.json
├── assets/                  # 页面渲染图、抽取图
└── provider/
    ├── paddleocr/page-0001.jsonl
    ├── mineru/page-0001.zip
    └── index.json           # asset_id / sha256 / bytes / provider / api_version / model
```

- 归档文件不可变；重跑写新文件并更新 `index.json`。
- `assets[]` 使用 `type=provider_raw_json` / `provider_raw_zip` 登记。
- 原始输入图：Paddle 仅返回签名 URL（`preprocessedImages`），**不依赖**该 URL 做长期引用；用本地渲染图作为 `ocr_input_image` 资产并把其上传统计写入 manifest。

## 5. 统一坐标模型

- 内部规范：`pixel_top_left` + `coordinate_frame ∈ {ocr_input_image, source_page}`，附 `image_width/height`、`page_width_pt/page_height_pt`、`render_dpi`。
- Provider 原始：`provider_bbox`（`coordinate_system ∈ {pixel_top_left, normalized_0_1, normalized_0_1000, pdf_point, unknown}` + `source_field`）。
- 换算表：
  - Paddle 像素 → 直接使用（帧=`ocr_input_image`）；仅当 `ocr_input_asset_id == source_page_asset_id` 且无方向/矫正时视为页图坐标（本次实测满足：6/6 页 `dataInfo == 渲染像素`、`useDocUnwarping=false`、`useDocOrientationClassify=false`）。
  - MinerU 0–1000 → `v/1000 × render_px`，用 `layout.json page_size(pt) × dpi/72 == render_px` 校验（本次 595pt→1653px）。
  - MinerU layout pt → `pt × dpi/72`。
  - MiddleJson 0–1 → 先按 `source_transform` 逆变换，再 `× page_size_pt → × dpi/72`。
- 帧不一致禁止合并；任何换算失败标 `coordinate_unverified`。

## 6. Schema

- 采用 `docs/v1.1/schemas/document.schema.json`（P0.1 修补版）。
- 相对设计包修复 7 项：`confidence` 可空、`block.table/formula/asset_id` 显式声明、`assets` 定义、顶层 `additionalProperties=false`、新增 `normalized_0_1000`、新增 `providerBBox`、asset `type` 枚举对齐。
- 仓库 `schemas/document.schema.json` 在 P1 前保持不变；迁移时保留 V1.0 读取兼容。

## 7. 缓存键增量

输入/页面图 hash；Provider + api_version + model + 阈值配置；原始 payload SHA-256；页面几何与坐标变换；纠错模型/Prompt/词典/规则版本；Adapter 版本（`adapter_version` 加入 manifest，API 字段变化时可失效）。

## 8. 失败降级（P0.1）

| 情况 | 行为 |
|---|---|
| 响应字段缺失/数组长度不一致 | 该 Region `alignment_status=unverified`，不生成 crop |
| Paddle 无 `dt_scores` | `detection_score=null`，`score_status=partially_available` |
| MinerU 无 `middle_json` | 正常走 CloudV4；不降级、不报错 |
| MinerU 无识别分数 | `recognition_score=null`，按其他证据处理，不拒绝、不填 0 |
| 表格样本缺失 | 表格能力标 `NOT_VERIFIED`，不对外声明 |
| 原始 payload 落盘失败 | 页面 `status=partial` 并写明确警告，不静默继续 |
