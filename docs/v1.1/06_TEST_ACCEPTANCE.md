# PDF Recognition Engine V1.1 — 测试与验收（P0.1 修订）

- 版本：V1.1.0 / P0.1 修订
- 依据：`audit/v1.1-p0/V1.1_PROVIDER_OUTPUT_AUDIT.md`
- 不变：V1.0 验收目标、盲测隔离原则、“Mock 测试不得称为真实盲测”

## 1. Adapter 契约测试（按实测响应结构）

### Paddle AI Studio jobs API v2
- 保存完整 JSONL 原始字节，断言落盘文件 SHA-256 == `response_sha256` 且文件存在于 `provider/paddleocr/`。
- 断言每行 `result.ocrResults[0].prunedResult` 中 `rec_texts/rec_scores/rec_polys` 三数组长度相等（本样本 6/6 页通过）；长度不等时 Adapter 必须输出 `alignment_status=unverified`。
- 断言 `detection_score is None` 且 `score_status == "partially_available"`（响应无 `dt_scores` 时：识别分存在、检测分缺失）。MinerU 无任何识别分时为 `not_provided`，两者不得混用；派生规则见 `regions/models.py::derive_score_status`。
- 断言 `text_rec_score_thresh`、`text_det_params`、`model_settings` 进入 `provider_config` 且与响应一致。
- 断言 `rec_polys` 坐标范围落在 `dataInfo.width/height` 内；覆盖测试：越界/NaN/反向矩形被拒绝。
- PP-StructureV3：断言 `parsing_res_list[].block_bbox` 生成 block 级 Region（`granularity=block`），`overall_ocr_res` 生成行级 Region，`formula_res_list` 生成公式 Region；断言 `layout_det_res.boxes[].score` **不出现在** `recognition_score`/`detection_score`。
- 断言表格：`table_res_list` 不存在时不得生成 cell Region，表格相关能力输出 `NOT_VERIFIED` 标记。
- 禁止断言存在 `dt_scores`（实测不存在）。

### MinerU Cloud API v4
- 保存完整结果 ZIP 并落盘 + SHA-256；断言 ZIP 成员清单含 `content_list.json`、`content_list_v2.json`、`layout.json`、`*_model.json`、`full.md`。
- 断言 Adapter **不要求** `middle_json.json`（样本不存在时正常完成）。
- 断言 `content_list_v2.json` 按页数组下标映射为 1-based 页号；`content_list.json` 的 `page_idx`（0-based）映射一致。
- 断言 `provider_bbox.coordinate_system == "normalized_0_1000"`、内部 bbox 像素值 = `value/1000 × render_px`；用 `layout.json page_size` 做几何一致性校验（`595pt→1653px@200dpi`）。
- 断言 `provider_stage == "postprocessed_parser_output"`、`raw_ocr_text is None`、`recognition_score is None`、`detection_score is None`。
- 断言 `model.json.score` 仅进入 `provider_internal_scores` 且 `status == "not_verified"`。
- 表格：样本无 table 类型时输出 `NOT_VERIFIED`，不得假设逐单元格 bbox。
- `MinerUMiddleJsonAdapter` 用构造的 2.1 样本测试：block 级、`normalized_0_1`、分数 `null/not_provided`、`source_transform` 逆变换。

## 2. 坐标用例（必测，P0.1 明确数值）

| 用例 | 通过标准 |
|---|---|
| Paddle rec_polys 叠加渲染页（6 页） | 行框与文字行对齐；坐标范围 0..1653/0..2509 |
| Paddle dataInfo vs 渲染像素 | 6/6 页相等 |
| MinerU content_list 0–1000 叠加渲染页（6 页） | 块框对齐；`px = v/1000 × render_px` |
| MinerU 0–1000 ↔ layout pt | `layout pt × 1000/page_size` 与 content_list 误差 ≤1（归一化 0–1000 单位；本次实测 `[197,82,874,107]` vs `[196,81,873,107]`） |
| MinerU layout.json 无 source transform | 直接使用 pt 坐标换算 |
| MinerU model.json 0–1 | 只归档，不生成 crop |
| 不同坐标帧合并 | 抛出/标记 `coordinate_unverified`，不合并 |
| 越界、缺失、NaN、反向矩形 | 拒绝该 Region |
| Paddle 若启用矫正 | 无逆变换时 crop 帧为 `rectified_page`，不得声称 source_page |

> 容差单位说明：三处阈值不可互相替换。上表「误差 ≤1」是**归一化 0–1000 坐标单位**；`P1_ACCEPTANCE_CHECKLIST.md` D-13 的「≤2pt」是**点（pt）坐标单位**；页面尺寸一致性容差为 **≤1pt**（`regions/coords.py::verify_page_geometry`、`adapters/mineru_v4.py` 的 `geometry_conflict` 判定）。

## 3. Schema 兼容测试

- `docs/v1.1/schemas/document.schema.json` Draft 2020-12 元校验通过。
- 设计包 `examples/correction_example.json` 通过；`confidence=null` + `table` + `provider_bbox(normalized_0_1000)` + `provider_raw_zip` 组合样本通过。
- V1.0 样例（`schema_version=1.0.0`）在 V1.1 校验下仅在版本字段失败；保留 V1.0 兼容读取测试。
- 禁止回到“`confidence` 非空 number”或“`assets` 无定义”的旧稿状态。

## 4. 结构保护（不变）

表格行列数、合并 span、阅读顺序、bbox、公式结构、页数与页面状态在纠错前后不变。

## 5. 真值标注与盲测门槛（不变）

Pilot ≥30 页 / 150 标注错误片段；自动接受准入 ≥100 页 / 500 标注片段并含足量正确文本；开发集与盲测集隔离；盲测集不得用于调阈值/改 Prompt。

## 6. 当前阻塞项（进入 P1 前必须跟踪）

| 项 | 状态 | 需要的动作 |
|---|---|---|
| Paddle 表格单元格定位 | NOT_VERIFIED | 用含表格的授权样本补测 `table_res_list` / `cell_box_list` / `table_ocr_pred` |
| MinerU 表格单元格定位 | NOT_VERIFIED | 用含表格的授权样本补测 table 类型输出与定位 |
| MinerU `model.json.score` 语义 | NOT_VERIFIED | 查官方文档或实测确认；未确认前只记录不决策 |
| Paddle 签名 URL 长期可访问性 | NOT_VERIFIED | 不以签名 URL 做资产引用，保留本地渲染图 |

## 7. 验收指标（不变 + P0.1 口径）

| 指标 | 要求 |
|---|---|
| Provider 原始响应落盘 | 100%（本次审计已实测可落盘） |
| 缺失分数/坐标伪造 | 0（`dt_scores` 缺失必须写 null） |
| Region 坐标来源声明 | 100% 含粒度/坐标系/坐标帧 |
| 内部 score 隔离 | 100%（layout 分类分与 model.json 分不进入 recognition_score） |
| R3 自动语义修改 | 0 |
| 纠错后 CER | 不得高于纠错前（Paddle/MinerU/二次 Paddle 分层报告） |
| R1 自动接受精确率 | ≥99.5% 且样本量达标，否则保持关闭 |
| Markdown/JSON 最终文本一致 | 100% |
