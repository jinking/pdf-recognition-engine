# 云端 Provider 接入核验（P0）

核验时间：2026-12-31。参数依据为官方文档及用户提供的 PaddleOCR AI Studio 样例；真实连通性依据后续 6 页扫描卷运行产物。密钥只从本地配置读取，未写入本记录。

## PaddleOCR

| 项目 | 已核验情况 |
|---|---|
| 官方控制台 | PaddleOCR-VL 官方 API 文档要求从 AI Studio 的 PaddleOCR task 页面获取 API_URL 与 TOKEN。用户提供的任务地址样例为 `https://paddleocr.aistudio-app.com/api/v2/ocr/jobs`；工程将其作为可覆盖配置。 |
| 认证 | 用户样例使用 `Authorization: bearer <token>`；AI Studio 公共 VL 示例使用 `Authorization: token <TOKEN>`。`PADDLEOCR_AUTH_SCHEME` 可配置，当前默认按用户样例设为 `bearer`。真实 token 未出现在本地进程环境，scheme 仍需真实调用确认。 |
| 模型 | 用户样例列出 `PP-OCRv6`、`PP-StructureV3` 和 `PaddleOCR-VL-1.8`。PaddleOCR 官方发布资料确认 VL-1.8 是当前文档解析管线版本。 |
| 输入、任务和轮询 | 官方 AI Studio 样例使用 `requests` 上传本地文件或传入 URL，轮询 `/api/v2/ocr/jobs/{jobId}`，完成后下载 JSONL 结果。引擎按页发送预检后需要云处理的页面图像，并保存 JSONL 中的 Markdown image/output image 资源。 |
| 费用、额度、输入限制、结果保留/删除 | 账号相关细节需要 AI Studio 控制台确认；当前公开页面未足以固定本工程可用的价格、账号配额及数据保留/删除条款。标记 `BLOCKED_EXTERNAL_CONFIGURATION`。 |
| 真实连通性 | 真实账号调用已完成：6/6 页成功，`PP-OCRv6` 提交、轮询和 JSONL 下载全链路通过。额度、计费及长时间限流仍需账号侧确认。 |

## MinerU

| 项目 | 已核验情况 |
|---|---|
| 官方入口 | 用户提供的官方 API 管理文档列出 MinerU API v4。基础地址为 `https://mineru.net/api/v4`。 |
| 认证 | API 管理页创建的 token，通过 `Authorization: Bearer <token>` 发送；工程只从 `MINERU_API_KEY` 环境变量读取。 |
| 模型 | 精准解析 API 支持 `pipeline`、`vlm`、`MinerU-HTML`；默认 `pipeline`，V1.0 配置选择 `vlm`。 |
| 本地文件上传流程 | `POST /file-urls/batch` 申请签名上传 URL，`PUT` 上传文件，随后轮询 `GET /extract-results/batch/{batch_id}`；单次最多申请 50 个 URL，签名 URL 有效 24 小时。批量请求中 `is_ocr` 属于每个 `files[]` 项；`model_version`、`enable_formula`、`enable_table` 属于顶层。任务完成提供 ZIP，内含 Markdown、JSON/content list 和资源。Provider 对 `content_list` 的 bbox 使用官方 0–1000 归一化坐标契约显式换算，不根据坐标值大小猜测单位。 |
| 限制与额度 | 精准解析文件上限 200 MB、200 页；支持 PDF、常见图片与 Office 格式。文档说明每账号每日 1000 页最高优先级解析额度，超出部分优先级降低。 |
| 价格、保留与删除 | API 文档未列出具体货币价格或结果保留时限；检查到的公开端点未列删除接口。此三项仍标记 `BLOCKED_EXTERNAL_CONFIGURATION`。 |
| 真实连通性 | 真实账号调用已完成：6/6 页成功，v4 申请签名 URL、上传、轮询和 ZIP 下载全链路通过。远端保留/删除、额度及计费仍需账号侧确认。代码从配置读取 key，不打印值。 |

## 环境快照

- Python：3.12.13
- OS / 架构：macOS Darwin 25.5.0，x86_64；Intel Core i7，6 核 / 12 逻辑核，16 GB 内存
- 可用磁盘：安装依赖后约 26 GiB
- 已安装并锁定：requests 2.34.2、PyMuPDF 1.28.2、pdfplumber 0.11.11、Pillow 13.0.0、jsonschema 4.26.0
- `uv.lock` 使用 Python 3.12 环境生成；`cryptography<45` 约束用于选取当前 macOS x86_64 可安装的 universal2 wheel，PDF 加密支持仍可用。

## 真实连通性复核（2026-12-31，后续运行）

本机已具备 `PADDLEOCR_ACCESS_TOKEN` 与 `MINERU_API_KEY`，在真实文件
`2026北京十四中初二12月月考数学.pdf`（6 页扫描件）上完成了两条云端链路的真实调用。

| Provider | 真实调用结果 | 证据 |
|---|---|---|
| PaddleOCR（AI Studio jobs api/v2） | 6/6 页成功，模型 `PP-OCRv6`；提交 → 轮询 → JSONL 下载全链路成功 | `output/doc_ddc9c30eb7b2e4240333/` |
| MinerU（api/v4，`model_version=vlm`） | 6/6 页成功；`/file-urls/batch` → 签名 URL 上传 → `/extract-results/batch` 轮询 → 结果 ZIP 下载全链路成功 | `output/mineru-compare/doc_ddc9c30eb7b2e4240333/` |

本机 DNS 使用 fake-IP 解析（公网域名解析到 `198.18.0.0/15`），MinerU 返回的签名
上传域名与结果域名因此不满足“必须解析为公网单播地址”的默认判定。配置
`PDF_ENGINE_ALLOWED_PROVIDER_IP_NETWORKS=198.18.0.0/15` 后，仅该 RFC 2544 fake-IP 网段
可以作为非公网例外；其他私网和保留地址仍拒绝。内置 NAT64/Teredo/6to4/IPv4-mapped
阻断、`PDF_ENGINE_BLOCKED_IP_NETWORKS` 以及回环与链路本地地址的硬拒也仍生效。该配置
写入 `manifest.json` 的 `configuration.provider_ip_allowlist`。

MinerU `content_list_v2.json` 为嵌套结构（`content.paragraph_content` 内嵌
`text` 与 `equation_inline`），原适配器只支持扁平的 `content_list.json`，导致结构化
结果退化为仅剩图片块。适配器已补充 v2 嵌套解析、v1 兼容与 `full.md` 兜底，并新增单元测试。

## 结论

P0 配置、Provider Protocol、依赖锁定和官方参数核验已完成，P3/P4 的真实网络链路也已分别验证。扫描卷对照产物证明 MinerU v2 结构化结果可以归一化为规范 JSON；这次 MinerU 结果是强制对照基线，不能当作当时默认路由的决策证据。默认扫描页路由的图像侧特征已在 P6 更新，是否通过 MinerU 实际处理仍需在更新后的路由下单独记录。费用、账号配额、结果保留/删除仍保持阻塞标记。

## 官方资料

- [PaddleOCR-VL AI Studio API 文档](https://ai.baidu.com/ai-doc/AISTUDIO/Qmx70b92q)
- [PaddleOCR 官方 Python API SDK 文档](https://github.com/PaddlePaddle/PaddleOCR/blob/main/docs/version3.x/inference_deployment/serving/paddleocr_official_api/python.en.md)
- [PaddleOCR 官方发布页](https://github.com/PaddlePaddle/PaddleOCR/releases)
- [MinerU API 管理与调用文档](https://mineru.net/apiManage/docs)
- [MinerU JSON 输出格式说明](https://opendatalab.github.io/MinerU/reference/output_files/)
- [MinerU 官方仓库 content-list bbox 坐标说明](https://github.com/opendatalab/MinerU/discussions/5179)

2026-12-31 再核对 MinerU API 管理页和官方输出说明后，将扫描 OCR 参数修正为每个文件项上的 `is_ocr: true`，并固定 content-list bbox 坐标单位。后续真实调用已完成；当前内容列表解析支持 v2 嵌套结构、v1 和 `full.md` 兜底。
