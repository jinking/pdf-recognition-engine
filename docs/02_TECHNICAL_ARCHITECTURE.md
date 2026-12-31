# PDF Recognition Engine V1.0 --- 技术架构文档

-   文档状态：已锁定
-   版本：V1.0

## 1. 架构原则

1.  原生 PDF 本地优先。
2.  先做页面预检，再选择解析引擎。
3.  页面级路由优先于整份文件级路由。
4.  PaddleOCR 与 MinerU 通过独立 Provider Adapter 接入。
5.  统一 JSON 是规范化结果的唯一事实来源。
6.  Markdown 从 JSON 生成，不允许各 Provider 分别生成互不一致的最终
    Markdown。
7.  失败重试只针对问题页面。
8.  所有路由决策必须可解释、可记录、可复现。

## 2. 逻辑架构

``` mermaid
flowchart TD
    A[PDF / Image Input] --> B[Input Validator]
    B --> C[Normalizer]
    C --> D[Page Splitter / Renderer]
    D --> E[Preflight Analyzer]
    E --> F[Page Router]
    F --> G[Native PDF Provider]
    F --> H[PaddleOCR Provider]
    F --> I[MinerU Provider]
    G --> J[Result Normalizer]
    H --> J
    I --> J
    J --> K[Quality Validator]
    K --> L{Pass?}
    L -->|Yes| M[Document JSON]
    L -->|No| N[Retry / Escalation]
    N --> F
    M --> O[Markdown Renderer]
    M --> P[Processing Manifest]
```

## 3. 模块设计

### 3.1 Input Validator

职责： - 检查文件扩展名与实际文件格式是否一致。 -
检查文件是否可读取、是否损坏。 - 计算 SHA-256。 - 提取文件大小、创建处理
ID。 - 识别 PDF 加密状态。

输出：`InputAsset`。

### 3.2 Normalizer

职责： - 统一方向、色彩模式和图片格式。 - 对 TIFF
多帧图片建立独立页面。 - 记录所有转换操作。 - 保留原始输入，不覆盖原件。

### 3.3 Page Splitter / Renderer

PDF 按页拆分为独立 Page Unit。 每页记录： - 原始页码。 - MediaBox /
CropBox。 - 页面宽高。 - 旋转角度。 - 渲染 DPI。 - 页面图像哈希。 - 原始
PDF 坐标与渲染像素坐标的变换矩阵。

独立图片作为单页 Document 输入。

### 3.4 Preflight Analyzer

预检只负责页面特征分析，不负责完整 OCR，也不负责生成最终内容。

#### 原生文字特征

-   可提取字符数。
-   字符解码异常率。
-   替换字符比例。
-   文本块数量。
-   文本块边界是否有效。
-   字体信息可用率。
-   重叠文本块比例。
-   文本坐标是否超出页面。
-   隐藏 OCR 层或重复文本的疑似迹象。

#### 图像特征

-   页面图片覆盖率。
-   大面积背景图像。
-   图片数量和尺寸。
-   图像区域与文字区域重叠。
-   页面是否主要由栅格图像组成。

#### 结构特征

-   栏数候选。
-   表格区域候选。
-   表格线条和单元格复杂度。
-   标题/正文区域分布。
-   公式区域候选。
-   图文混排程度。
-   阅读顺序不确定性。

预检结果必须带 `feature_version`，便于后续比较规则版本。

### 3.5 Native PDF Provider

主工具： - PyMuPDF：文字、字体、坐标、图片和页面结构。 - PyMuPDF table
extraction：原生表格初步提取。 -
pdfplumber：表格与文字几何分析的备用路径。

职责： - 直接提取原生文字。 - 恢复文本块和基础阅读顺序。 -
尝试提取原生表格。 - 输出统一 Block / Table 数据。 -
对无法可靠恢复的页面返回质量告警，而不是伪造结构。

### 3.6 PaddleOCR Provider

职责： - 普通中文文字识别。 - 数字和中英文混排识别。 -
常规表格、固定表单的结构解析。 - 返回文本、坐标、表格结构及 Provider
原始元数据。

Provider 内部区分任务类型： - `text_ocr` - `document_structure`

具体模型 SKU、API
版本、认证方式、文件限制和价格必须通过官方控制台及文档进行接入前核验，并放在配置层。

### 3.7 MinerU Provider

职责： - 多栏文档。 - 复杂表格和跨页表格。 - 公式密集页面。 -
图文混排和复杂阅读顺序。 - 文档结构恢复。

V1.0 优先评估 MinerU VLM 路径。Pipeline/VLM 模式应作为 Provider
配置，不在核心路由代码中写死。

### 3.8 Result Normalizer

将不同 Provider 的输出统一为： - Document - Page - Block - Table -
TableCell - Formula - Figure - ProcessingAttempt - QualityReport

必须保留 Provider 原始结果引用或原始结果文件哈希，以便排查适配器错误。

### 3.9 Quality Validator

检查： - 页面覆盖率。 - 文本为空或异常短。 -
替换字符、乱码和重复文本。 - 坐标越界。 - 阅读顺序异常。 -
表格行列异常。 - 数字字段异常。 - Provider 返回错误或部分结果。

质量检查结果是风险信号，不等于人工真值。不得把 OCR 自带 confidence
直接当作 CER 或准确率。

### 3.10 Markdown Renderer

Markdown 只由规范化 JSON 生成。 必须支持： - 标题层级。 - 段落。 -
有序/无序列表。 - 表格。 - 公式。 - 图片引用。 - 页面分隔标记。

无法无损表达的布局信息保留在 JSON 中，并在 Markdown 中以引用或说明表示。

## 4. Provider 接口

建议定义统一协议：

``` python
class DocumentProvider(Protocol):
    provider_name: str

    def capabilities(self) -> ProviderCapabilities:
        ...

    def parse_page(
        self,
        page: PageInput,
        options: ParseOptions
    ) -> ProviderResult:
        ...
```

`ProviderCapabilities` 至少声明： - 支持的输入格式。 -
支持的任务类型。 - 是否支持表格。 - 是否支持公式。 - 是否返回坐标。 -
是否返回置信度。 - 文件大小与页数限制。 - API 版本和模型版本。

Provider 不得决定最终路由，也不得自行重试其他 Provider。

## 5. 运行与任务状态

建议状态： - `queued` - `preflight` - `routed` - `processing` -
`validating` - `completed` - `partial` - `failed` - `needs_review`

每页独立记录状态。文档级状态由页面状态汇总，不得覆盖单页失败信息。

## 6. 缓存与幂等

缓存键至少包含： - 输入文件 SHA-256。 -
页面图像哈希或原生页面内容哈希。 - Provider 名称。 - 模型 SKU / 版本。 -
解析参数。 - 预处理版本。 - 路由规则版本。

任一关键项变化，缓存必须失效。

## 7. 云端调用与安全

用户已授权 V1.0 输入文件可使用云端服务，但执行仍由路由器决定。

要求： - 全部 API 通过 HTTPS。 - API Key
从环境变量或密钥管理服务读取。 - 禁止把 Key 写入源码、日志和测试报告。 -
日志不记录完整文档正文或图片内容。 - 记录上传时间、远端任务
ID、删除状态。 - Provider 支持删除远端文件时，按配置清理。 -
临时文件采用可配置 TTL。 - 上传失败、超时和服务端错误必须可恢复。

## 8. 配置结构

建议配置：

``` yaml
document_engine:
  output:
    formats: [json, markdown]
  routing:
    granularity: page
    region_fallback_enabled: true
    max_escalations_per_page: 1
  native_pdf:
    enabled: true
    primary: pymupdf
    fallback: pdfplumber
  providers:
    paddleocr:
      enabled: true
      endpoint: ${PADDLEOCR_ENDPOINT}
      api_key: ${PADDLEOCR_API_KEY}
      model_text: ${PADDLEOCR_TEXT_MODEL}
      model_structure: ${PADDLEOCR_STRUCTURE_MODEL}
    mineru:
      enabled: true
      endpoint: ${MINERU_ENDPOINT}
      api_key: ${MINERU_API_KEY}
      mode: vlm
  quality:
    require_all_pages_accounted: true
    fail_on_invalid_schema: true
```

Endpoint、模型 SKU
和认证字段必须依据实际开通的官方服务填写，不得使用猜测值。

## 9. 推荐工程目录

``` text
pdf-recognition-engine/
├── docs/
├── src/pdf_recognition/
│   ├── ingestion/
│   ├── normalization/
│   ├── rendering/
│   ├── preflight/
│   ├── native_pdf/
│   ├── routing/
│   ├── providers/
│   │   ├── base.py
│   │   ├── paddleocr/
│   │   └── mineru/
│   ├── normalization_output/
│   ├── validation/
│   ├── markdown/
│   ├── cache/
│   └── cli/
├── schemas/
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── benchmark/
│   └── fixtures/
├── benchmarks/
├── scripts/
├── examples/
├── AGENTS.md
├── pyproject.toml
└── README.md
```
