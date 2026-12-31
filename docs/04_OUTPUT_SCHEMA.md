# PDF Recognition Engine V1.0 --- 输出 Schema 规范

-   文档状态：已锁定
-   版本：V1.0
-   规范事实来源：`schemas/document.schema.json`
-   输出：`document.json` + `document.md`

## 1. 基本原则

1.  JSON 是唯一规范化结果。
2.  Markdown 必须由 JSON 生成。
3.  Provider 原始输出不得直接作为最终输出。
4.  所有块均应能追溯到原始文档和页面。
5.  坐标必须声明坐标系、单位和页面尺寸。
6.  不确定内容必须显式标记，不得静默猜测。
7.  缺失内容与空内容必须区分。
8.  页面失败也必须保留页面记录。

## 2. 文件产物

每次处理生成：

``` text
output/
└── <document_id>/
    ├── document.json
    ├── document.md
    ├── manifest.json
    └── assets/
        ├── page-0001.png
        └── ...
```

`assets/`
仅保存被输出引用的必要图像资源或裁剪区域。原始输入不在输出目录中被覆盖。

## 3. 顶层结构

`document.json` 包含： - `schema_version` - `document` - `pages` -
`processing` - `quality_summary` - `assets`

## 4. 文档字段

  字段               类型       说明
  ------------------ ---------- ------------------------------------
  document_id        string     稳定处理 ID
  source_name        string     原始文件名
  source_sha256      string     原始文件哈希
  source_mime_type   string     检测到的 MIME
  source_type        enum       pdf / image
  page_count         integer    页面数；图片为 1，多帧 TIFF 按帧数
  language           array      识别语言
  created_at         datetime   处理开始时间
  completed_at       datetime   处理结束时间
  status             enum       completed / partial / failed

## 5. 页面字段

每个页面包含： - `page_number` - `page_width` - `page_height` -
`rotation` - `coordinate_system` - `source_type`：native_pdf /
scanned_pdf / hybrid / image - `route` - `status` - `blocks` -
`quality` - `processing_attempts`

页码从 1 开始。

## 6. Block 类型

V1.0 支持： - `heading` - `paragraph` - `list` - `table` - `formula` -
`figure` - `caption` - `header` - `footer` - `footnote` - `stamp` -
`handwriting` - `unknown`

每个 Block 包含： - 唯一 `block_id` - `type` - `text`（适用时） -
`bbox` - `reading_order` - `confidence`（Provider 有返回时） -
`provider` - `source_region` - `warnings`

## 7. 坐标规范

统一采用页面左上角为原点的坐标： - 单位：PDF point。 -
`bbox`：`[x0, y0, x1, y1]`。 - 页面尺寸以 point 表示。 -
图片输入转换为页面坐标时，记录原图宽高和缩放变换。 - PDF
CropBox、MediaBox、旋转和渲染变换必须可追溯。

若 Provider 坐标不是统一坐标，适配器必须转换，并记录原始坐标信息。

## 8. 表格规范

表格包含： - `table_id` - `bbox` - `row_count` - `column_count` -
`cells` - `html`（可选） - `markdown`（可选的缓存表示）

每个单元格包含： - `row_index` - `column_index` - `row_span` -
`column_span` - `text` - `bbox` - `confidence` - `is_header`

合并单元格必须使用 span 字段表达，不能通过重复文字伪造合并关系。

## 9. 公式规范

公式包含： - 原始识别文本。 - LaTeX（若 Provider 能提供）。 - bbox。 -
识别状态。 - 置信度（若可用）。 - 原始 Provider 内容引用。

不能可靠识别时，`latex` 应为空并附带 warning，不得生成猜测公式。

## 10. 质量规范

页面质量至少包含： - `text_layer_quality` - `text_completeness_status` -
`structure_status` - `reading_order_status` - `table_status` -
`warnings` - `needs_review`

质量状态使用枚举，不以未经校准的单一浮点数代表真实准确率。

## 11. 处理尝试记录

每次解析尝试记录： - Provider 名称。 - 模型 SKU / 版本。 - API 版本。 -
任务类型。 - 开始和结束时间。 - 耗时。 - 费用或用量（可获取时）。 -
成功/失败状态。 - 失败代码。 - 输入页面哈希。 - 原始响应哈希或归档引用。

## 12. Markdown 生成规范

Markdown 由 JSON 渲染： - 标题使用 `#` 至 `######`。 - 段落按
`reading_order` 输出。 - 表格输出 Markdown 表格。 - 公式使用 `$...$` 或
`$$...$$`。 - 图片使用相对资源路径。 - 页面之间使用明确分隔标记，例如
`<!-- page: 2 -->`。 - 对不确定内容添加可见标记，不得静默删除。 -
页眉、页脚和脚注可按配置输出，但 JSON 中必须保留。

## 13. 示例

``` json
{
  "schema_version": "1.0.0",
  "document": {
    "document_id": "doc_01",
    "source_name": "sample.pdf",
    "source_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "source_mime_type": "application/pdf",
    "source_type": "pdf",
    "page_count": 1,
    "language": ["zh-CN"],
    "status": "completed"
  },
  "pages": [
    {
      "page_number": 1,
      "page_width": 595.0,
      "page_height": 842.0,
      "rotation": 0,
      "coordinate_system": "top_left_pdf_point",
      "source_type": "native_pdf",
      "route": "native_pdf",
      "status": "completed",
      "blocks": [
        {
          "block_id": "p1_b1",
          "type": "heading",
          "text": "项目说明",
          "bbox": [50.0, 60.0, 300.0, 90.0],
          "reading_order": 1,
          "provider": "pymupdf",
          "warnings": []
        }
      ],
      "quality": {
        "text_completeness_status": "pass",
        "structure_status": "pass",
        "reading_order_status": "pass",
        "table_status": "not_applicable",
        "needs_review": false,
        "warnings": []
      },
      "processing_attempts": []
    }
  ],
  "processing": {
    "engine_version": "1.0.0",
    "routing_rules_version": "1.0.0"
  },
  "quality_summary": {
    "status": "pass",
    "pages_passed": 1,
    "pages_failed": 0,
    "pages_needing_review": 0
  },
  "assets": []
}
```

完整机器可校验 Schema 见 `schemas/document.schema.json`。
