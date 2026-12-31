# PDF Recognition Engine V1.1 — 产品需求（P0.1 修订）

- 版本：V1.1.0 / P0.1 修订（基于真实 Provider 输出审计 `audit/v1.1-p0/V1.1_PROVIDER_OUTPUT_AUDIT.md`）
- 基线：V1.0 PRD（`docs/01_PRODUCT_REQUIREMENTS.md` 不覆盖）
- 相对 V1.1 设计包的变更：Provider 能力表、FR-18/20/22/27、成功标准口径按实测修正

## 1. 定位（不变）

接收 PDF 或独立图片，判断页面内容与结构，选择本地原生解析、PaddleOCR 或 MinerU，输出可追溯结构化 JSON 与确定性派生的 Markdown；V1.1 在标准化之后增加 OCR 文本校准，目标是减少 OCR 错字、漏字、多字，不润色、不改写。

## 2. V1.0 锁定决策（不变）

输入仅 PDF/图片；原生 PDF 本地优先；普通扫描文字 PaddleOCR；常规表格/表单 PaddleOCR 结构解析；复杂文档 MinerU VLM；页面级路由；Python 核心库 + CLI；JSON 为唯一事实来源；允许云端但按路由与策略；不部署本地 VLM；不做文件分类/命名/目录整理/复制/移动/删除。

## 3. Provider 能力（P0.1 实测修正）

| 能力 | Paddle AI Studio jobs API v2 | MinerU Cloud API v4 |
|---|---|---|
| 接入模型（实测） | `PP-OCRv6`（text_ocr）、`PP-StructureV3`（document_structure） | `model_version=vlm`（ZIP 标注 `_version_name=3.4.4`、`hybrid`） |
| 原始文本 | `prunedResult.rec_texts`（`raw_ocr`）；StructureV3 `overall_ocr_res.rec_texts` | `content_list*.content/text`（`postprocessed_parser_output`，非 raw OCR） |
| 识别分数 | `rec_scores` 行级 0–1，可用 | 默认无；`model.json.score` 仅 `ocr_text/inline_formula` 有，语义未文档化 |
| 检测分数 | **不提供**（仅 `dt_polys`） | 不提供 |
| 行/块坐标 | `rec_polys`/`rec_boxes`（行）、`parsing_res_list.block_bbox`（块）、`formula_res_list.dt_polys` | `content_list` 块级 0–1000；`layout.json` block/line/span pt；`model.json` 0–1 |
| 页面尺寸 | `dataInfo.width/height`（像素）；pt 尺寸本地已知 | `layout.json pdf_info[].page_size`（pt） |
| MiddleJson | 不适用 | **Cloud v4 不提供**；仅本地 4.5.6 可选 |
| 表格单元格 | 本样本未出现 `table_res_list`，待表格样本验证 | 本样本无 table 类型，待验证 |

## 4. 功能需求（P0.1 修订）

| ID | 功能 | 修订后要求 |
|---|---|---|
| FR-17 | OCR 后处理入口 | 仅对 OCR/图像来源文本启动语义纠错；原生 PDF 默认跳过（不变） |
| FR-18 | Provider 原始响应归档 | **必须落盘**完整 JSONL / ZIP 字节（`provider_raw_json` / `provider_raw_zip` asset）+ SHA-256；禁止只存哈希 |
| FR-19 | 文本来源分层 | `raw_provider_payload` / `raw_ocr_text` / `provider_text` / `normalized_text` / `final_text`；MinerU 不得填 `raw_ocr_text` |
| FR-20 | 分数与坐标保留 | 拆存 `recognition_score` 与 `detection_score`；缺失写 `null` + `score_status`；同时保留内部统一 bbox 与 `provider_bbox`（含 `normalized_0_1000`） |
| FR-21 | 基础规范化 | 确定性空白/编码/换行规则，逐规则留痕（不变） |
| FR-22 | 错误候选检测 | Paddle：优先 `rec_scores` + 异常字符 + 词典；MinerU：无识别分数，按异常字符/词典/跨 Provider 差异，**不因缺分拒绝** |
| FR-23 | 文本纠错 Provider | 统一接口接入 pycorrector 或经评测模型（不变） |
| FR-24 | 最小差异输出 | 局部替换 + Unicode 偏移，禁止整段润色（不变） |
| FR-25 | 区域定位 | 候选偏移映射到 TextRegion；Paddle 行级，MinerU 块级；坐标帧不一致禁止合并 |
| FR-26 | 原图视觉核验 | 记录 source_frame / bbox / 变换 / crop hash；Paddle crop 来自 `ocr_input_image`，MinerU crop 来自 `source_page` |
| FR-27 | 风险策略 | R0–R3 不变；分数缺失不得视为低置信度；Provider 内部 score（`layout_det_res.score`、`model.json.score`）不得进入 R1 自动接受判定 |
| FR-28 | 决策与复核 | pending / auto_accepted / human_accepted / rejected / abstained（不变） |
| FR-29 | 修改可追溯 | 候选、方法、模型版本、原图区域、核验结果、决策（不变） |
| FR-30 | Markdown 派生 | 用 `final_text`，待复核项文末可见（不变） |
| FR-31 | 纠错评测 | CER / Precision / Recall / Overcorrection / Critical Field Accuracy / Auto-Accept Precision；分层报告 Paddle / MinerU / 二次 Paddle（不变） |
| FR-32 | Provider Adapter | **`PaddleAIStudioJobsV2Adapter`、`MinerUCloudV4Adapter` 为主；`MinerUMiddleJsonAdapter` 可选**；统一 `TextRegion` |
| FR-33 | 领域词典 | 版本化，四类词典（不变，P1） |
| FR-34 | CLI 复核 | 查看/接受/拒绝/导出待复核（不变，P1） |
| **FR-35** | 未验证能力标记 | 表格单元格定位、MinerU 内部 score 语义在授权样本实测前必须标 `NOT_VERIFIED`，不得写为已支持 |
| **FR-36** | 内部 score 隔离 | `layout_det_res.boxes[].score`（版面分类）与 `model.json.score`（VLM 内部）只存 `provider_internal_scores`，默认 `not_verified`，不参与自动接受 |

## 5. 成功标准（P0.1 口径）

1. 100% 已调用 Provider 的页面落盘原始 JSONL/ZIP + SHA-256，或明确记录不可获取原因。
2. 100% 已接受修改有可追溯纠错记录。
3. R3 字段自动语义修改 = 0。
4. 缺失坐标/分数伪造 = 0；`detection_score` 在实测不提供时必须为 `null`。
5. 纠错后 CER 不高于纠错前（分层报告）。
6. Markdown 与 JSON 最终文本一致。
7. Schema 校验通过率 100%（V1.1 修订 Schema）。
8. 无法核验的候选保留原文并进入复核队列。
9. `NOT_VERIFIED` 项（表格定位、MinerU 内部 score）未实测前不得对外声明为能力。
