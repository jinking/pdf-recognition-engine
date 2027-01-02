# PDF Recognition Engine V1.2 — Document Schema 与 V1.1 → V1.2 兼容策略

- Schema 文件：`schemas/document.v1.2.schema.json`（`$id` 为占位域名 `example.invalid`，与仓库已有 Schema 一致）
- Schema 版本常量：`SCHEMA_VERSION = "1.2.0"`（`version.py`）
- 支持读取：`SUPPORTED_SCHEMA_VERSIONS = ("1.0.0", "1.1.0", "1.2.0")`
- 校验入口：`pdf_recognition_engine.validation.validate_document()` / `load_document_compatible()`

## 1. 层级模型

```text
Document
├─ schema_version = "1.2.0"
├─ document { document_id, source_*, page_count, status, created_at, completed_at, ... }
├─ pages[]
│   ├─ page_number / page_width / page_height / rotation / source_type / route / status
│   ├─ coordinate_system = "top_left_pdf_point"
│   ├─ regions: TextRegion[]            ← V1.2 规范位置（页内唯一 region_id）
│   ├─ blocks: Block[]                  ← block.region_ids 引用本页 regions
│   ├─ quality                          ← V1.1 兼容质量信号（+ V1.2 决策摘要）
│   ├─ quality_report                   ← V1.2 七维度质量报告
│   ├─ route_plan                       ← V1.2 可执行路由计划
│   ├─ processing_attempts[]            ← 所有尝试（含失败/被取代的尝试）
│   └─ routing_trace                    ← 升级与失败分类轨迹
├─ processing { engine_version, routing_rules_version, preflight_feature_version, providers[], pages[] }
├─ quality_summary
└─ assets[] { asset_id, type, path, sha256, ... }
```

### 1.1 TextRegion（`$defs.textRegion`）

- 必填：`region_id`, `page_number`, `provider`, `provider_stage`, `granularity`, `text`, `score_status`
- 常用可选：`bbox`（统一页面坐标，`{coordinate_system, coordinates}`）、`provider_bbox`（Provider 原始坐标）、`source_asset_id`、`provider_payload_asset_id`、`crop_asset_id`、`alignment_status`、`recognition_score` / `detection_score`（仅原始分数，`score_status` 说明"provider_reported"/"unavailable"等语义）
- Region ID 在页内唯一；`page_number` 必须与所属 Page 一致。

### 1.2 Block（`page.blocks[]`）

- 必填：`block_id`, `type`, `text`, `reading_order`, `provider`, `warnings`, `region_ids`
- `region_ids: string[]` 是该 Block 拥有的本页 Region ID 列表；一个 Block 可引用多个 Region。
- `bbox` 为统一页面坐标的 `[x0, y0, x1, y1]`；`provider_bbox` 保留 Provider 原始坐标。
- `source_region` 仅作为 V1.1 历史兼容字段保留于 Schema，V1.2 新输出由 `normalize_page_relations()` 移除，规范关系以 `Page.regions` + `Block.region_ids` 为准。

### 1.3 QualityReport（`$defs.qualityReport`）

- 必填：`page_number`, `dimensions`, `overall_status`, `hard_failures`, `warnings`, `recommended_action`, `quality_policy_version`；可选 `decision_reasons`。
- `dimensions` 固定含 `text / structure / table / formula / reading_order / coordinate / asset` 七个键，每项为 `dimensionReport { dimension, status, findings[], engineering_indicators, content_indicators }`。
- `status ∈ pass | warning | fail | not_applicable`；`recommended_action ∈ accept | retry | escalate | partial | review`。

### 1.4 RoutePlan（`$defs.routePlan`）

- 必填 9 字段：`primary`, `fallbacks`, `task_type`, `max_attempts`, `retry_policy`, `escalation_conditions`, `budget_policy`, `reason`, `rules_version`。

## 2. Schema 校验之外的语义校验（`validate_document_model`）

JSON Schema 负责结构与枚举；以下关系由 `pdf_recognition_engine.models` 在 V1.2 校验时追加，违反即失败：

| 规则 | 位置 |
|---|---|
| 页内 `region_id` 唯一；Block `region_ids` 无重复、无空串、必须引用当前页已存在的 Region | `models/page.py`, `models/block.py` |
| `Block.region_ids` 与历史 `source_region` 若同时存在必须一致 | `models/block.py` |
| Region 的 `page_number` 必须等于所属 Page | `models/region.py` |
| 页内 `block_id` 唯一 | `models/page.py` |
| Region 必须有来源：`provider` + 有效 `source_asset_id`（引用 `document.assets`）；`crop_asset_id`/`provider_payload_asset_id` 如存在必须引用有效资产 | `models/region.py` |
| 不允许无来源的虚假 Region（无 provider 或引用不存在的资产） | `models/region.py` |
| 坐标系统必须明确：Page 的 `coordinate_system` 非空；Region 的 `bbox` / `provider_bbox` 必须声明受支持的坐标系且坐标为有限数值；完全没有几何信息的纯文本 Region（如 PaddleOCR markdown 图片引用）由 `normalize_region()` 显式记 `coordinate_system = "unknown"`、`alignment_status = "not_applicable"`，不得留空 | `models/page.py`, `models/region.py` |
| `alignment_status` 取受支持枚举 | `models/region.py` |
| 资产 `asset_id` 非空且唯一 | `models/document.py` |
| `page_number` 为正整数且页内唯一 | `models/page.py`, `models/document.py` |

`validate_document()` 在 `schema_version == "1.2.0"` 且未传入自定义 `schema_path` 时自动追加 `validate_document_model()` 的结果。

## 3. V1.1 → V1.2 兼容策略

### 3.1 读取兼容（不修改旧文件）

- `load_document_compatible(data)`：按输入的 `schema_version` 直接返回原文档（不隐式改写）。V1.0/V1.1 文档继续用原 Schema 校验，保持通过。
- 所有历史样例（`examples/document.sample.json`、`examples/correction_example.json`）保持原 `schema_version` 不变且仍通过原 Schema 校验；V1.2 测试 `tests/unit/test_v12_schema.py` 覆盖。

### 3.2 显式迁移（`migrate_document_to_v12`）

输入 V1.0/V1.1 文档，输出新的 V1.2 文档（不修改入参）：

1. 每个 Block 的嵌入 `source_region` 对象移入所属 `Page.regions`，并写入 `Block.region_ids[0]`；多个 Block 指向同一 Region 且内容一致时自动去重，内容冲突则抛出 `ValueError`（不静默丢弃）。
2. 嵌入 Region 缺少 `alignment_status` 时补 `"not_applicable"`；缺少 `coordinate_system` 时从 `bbox.coordinate_system` / `provider_bbox.coordinate_system` 推导；缺少 `source_asset_id` 时使用页面已有的 `ocr_input_asset_id` 或 `source_page_asset_id`。每个派生字段计入 `derived_compatibility_fields`。
3. 仅从页面已有数据派生兼容字段，**不改写任何 Provider 原始证据资产**（`assets[]` 与原始 payload 文件逐字节不变，测试断言 `migrated["assets"] == original["assets"]`）。
4. 输出顶层 `migration: { from_schema_version, to_schema_version, derived_compatibility_fields, note }`，并置 `schema_version = "1.2.0"`。

### 3.3 引擎新输出

新运行由 `engine.run_document()` 直接产出 V1.2 文档：

- adapter 仍产出内嵌 `source_region` 的 Block（adapter 版本不变），页面装配时经 `normalize_page_relations()` 统一为页级 `regions` + `block.region_ids`，并保留 `source_region` 之外的原有字段。
- 规范化只在页内内存对象上进行，不改变已落盘的 Provider payload 与 `provider/index.json`。
- 新输出的 `schema_version` 由 `SCHEMA_VERSION = "1.2.0"` 驱动。

## 4. 验收结果

- V1.1/V1.0 历史样例通过原 Schema：`tests/unit/test_v12_schema.py`、`tests/unit/test_version_contract.py`。
- 迁移后 V1.2 文档 100% 通过 `validate_document`（Schema + 语义校验）：`test_v10_and_v11_documents_migrate_to_v12_without_losing_data` 等。
- 新运行产物 100% V1.2 Schema + 语义校验通过：`test_v12_schema.py`、`test_engine_v11_pipeline.py`、`test_quality_evaluator.py`、`test_v12_routing.py` 的端到端断言。
- `examples/document.v1.2.sample.json` 通过 V1.2 校验（`pdf-engine validate` 亦通过，见测试报告）。
