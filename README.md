# PDF Recognition Engine V1.1

独立的 PDF 和图片页面识别工程。输入 PDF、PNG、JPG/JPEG、TIFF/TIF 或 WEBP；按页预检、路由并输出 schema 校验后的 JSON、由 JSON 生成的 Markdown 和运行 manifest。

## V1.1 说明

V1.1 在 V1.0 链路上补齐 Provider 原始证据、统一坐标模型与版本化 Schema，核心变化：

- **原始证据落盘**：Paddle JSONL 与 MinerU 结果 ZIP 在解析前写入 `output/doc_<hash>/provider/<provider>/page-000N.<jsonl|zip>`，并在 `provider/index.json` 登记 SHA-256 与字节数；重跑内容不同不会覆盖旧证据。缺失的分数写 `null`，不伪造。
- **统一区域与坐标**：页面新增 `regions` 承载行级/块级/公式级识别区域；内部 `bbox` 统一为 `pixel_top_left`，同时保留 Provider 原始 `provider_bbox` 与原始坐标系（Paddle 像素坐标、MinerU `normalized_0_1000`）；`provider_stage` 区分原始 OCR 与解析器后处理输出。
- **分数拆分与隔离**：`recognition_score` 与 `detection_score` 分离，`score_status` 标注可得性；Paddle `layout_det_res` 分类分与 MinerU `*_model.json.score` 只写入 `provider_internal_scores`，不作为 OCR 分数。
- **Provider Adapter**：`paddle_ai_studio_jobs_v2`（PP-OCRv6 行级、PP-StructureV3 块级与公式）与 `mineru_cloud_v4`（`content_list_v2` + `layout.json` 交叉校验，不依赖 `middle_json.json`）；Adapter 版本进入页面缓存指纹。
- **V1.1 Schema 与主链路**：输出 `schema_version` 为 `1.1.0`（`schemas/document.v1.1.schema.json`），页面记录新增 `render_dpi` / `source_page_asset_id` / `ocr_input_asset_id`，块记录新增 `recognition` / `provider_bbox` / `source_fields` / `alignment_status`；`pdf-engine validate` 按 `schema_version` 自动选择 V1.0 或 V1.1 Schema，V1.0 文档仍可读取。
- **保持 NOT_VERIFIED**：Paddle 与 MinerU 的表格单元格定位、MinerU `*_model.json.score` 语义均未获验证，当前只保留块级 bbox 并输出警告，不生成单元格坐标。

## P1.6–P1.8 专项整改

- **坐标可信度（P1.6）**：Paddle 像素坐标与 MinerU `normalized_0_1000` 坐标必须落在有效范围内且为有限数值、矩形具有正面积，否则该 Region 记 `bbox=null` + `alignment_status=unverified` 并保留原始 `provider_bbox`，**不做静默裁剪**。MinerU `layout.json` 的页宽与页高同时与本地渲染页比对，偏差 >1pt 即判定几何冲突。
- **数据完整性（P1.7）**：Provider 内部分数与 Adapter 诊断（`provider_internal_scores`、`adapter_extra`）沿 AdapterResult → ProviderResult → `processing_attempts[].adapter` → `document.json` 完整传递，且与 OCR 分数严格隔离；原始响应资产按处理过程累计归档，`provider/index.json` 与磁盘文件在运行结束时做唯一性 / 存在性 / 大小 / SHA-256 一致性校验。
- **独立验收（P1.8）**：`tests/fixtures/providers/` 提供由真实审计响应**脱敏变换**而来的强制回放 Fixture（含 SHA-256 登记，测试不 skip）；`tests/unit/test_real_provider_outputs.py` 是可选的私有审计回放，缺少审计包时自动 skip；`.github/workflows/ci.yml` 在干净环境执行 Ruff、全量测试、Fixture 回放、Schema 校验与构建，全程不调用付费 API。

整改与验收明细见 [`docs/v1.1/P1.6_P1.8_REMEDIATION_REPORT.md`](docs/v1.1/P1.6_P1.8_REMEDIATION_REPORT.md)，Fixture 出处见 [`tests/fixtures/providers/PROVENANCE.md`](tests/fixtures/providers/PROVENANCE.md)。

## 版本

三个版本轴彼此独立，统一声明在 `src/pdf_recognition_engine/version.py`，由 `tests/unit/test_version_contract.py` 守护：

| 版本轴 | 当前值 | 含义 |
|---|---|---|
| Engine Version | 1.1.0 | 安装的引擎包版本 |
| Schema Version | 1.1.0 | 新产出 `document.json` 的契约版本（V1.0 文档仍可读取） |
| Adapter Version | 1.1.0 / 1.0.0 | 各 Adapter 的解析契约版本；可选的 `mineru_middle_json` 未启用，契约未变，仍为 1.0.0 |

实现说明见 [`docs/v1.1/P1.5_MAINLINE_INTEGRATION_NOTES.md`](docs/v1.1/P1.5_MAINLINE_INTEGRATION_NOTES.md)，验收清单见 [`docs/v1.1/P1_ACCEPTANCE_CHECKLIST.md`](docs/v1.1/P1_ACCEPTANCE_CHECKLIST.md)。P0 真实 Provider 输出审计文档为 `audit/v1.1-p0/V1.1_PROVIDER_OUTPUT_AUDIT.md`（真实响应与页面图体积较大，未随仓库分发）。

## 安装

需要 Python 3.11 或更新版本。`requests` 已列为必需依赖。

```bash
uv sync --extra dev
# 或
python -m pip install -e '.[dev]'
```

## 配置

复制 `.env.example` 为项目根目录的 `.env` 并填入本地配置，或由启动环境注入变量。`Settings.from_env()` 会读取 `.env`，当前进程环境变量优先；不要把真实密钥写入 `.env.example`、源码或提交记录。

- PaddleOCR：`PADDLEOCR_ACCESS_TOKEN`、`PADDLEOCR_JOB_URL` 和 `PADDLEOCR_AUTH_SCHEME`。授权头格式及模型 SKU 可配置；首次接入必须通过实际账号真实调用确认。
- MinerU：`MINERU_API_KEY`、`MINERU_ENDPOINT`、`MINERU_MODE`。Provider 只读取环境变量，不会显示密钥。
- 稳定性：`PDF_ENGINE_MAX_PROVIDER_ATTEMPTS`、`PDF_ENGINE_RETRY_BACKOFF_SECONDS`、`PDF_ENGINE_MIN_REQUEST_INTERVAL_SECONDS`、`PDF_ENGINE_MAX_PROVIDER_CONCURRENCY`；`PDF_ENGINE_BLOCKED_IP_NETWORKS` 可配置额外拒绝的 CIDR 网段。若本机 fake-IP DNS 把公网域名映射到 `198.18.0.0/15`，可用 `PDF_ENGINE_ALLOWED_PROVIDER_IP_NETWORKS=198.18.0.0/15` 显式放行；该例外只适用于 RFC 2544 fake-IP 网段，其他私网/保留地址仍被拒绝，NAT64/Teredo/6to4、回环和链路本地地址的硬拒也继续生效。
- 页面与输出：`PDF_ENGINE_RENDER_DPI`、`PDF_ENGINE_OUTPUT_DIR`、`PDF_ENGINE_CACHE_DIR`、`PDF_ENGINE_REQUEST_TIMEOUT`、`PDF_ENGINE_POLL_TIMEOUT`。

当前 PaddleOCR 与 MinerU 真实账号调用状态和官方 API 限制记录在 [`docs/provider-api-verification.md`](docs/provider-api-verification.md)。缺少凭据时页面会保存明确的 `BLOCKED_EXTERNAL_CONFIGURATION` 失败尝试，不会模拟成功。

## 运行

处理一个或多个文件：

```bash
pdf-engine process input.pdf scan.png --output-dir output
```

续跑会只复用输入哈希、预检版本、路由、服务 endpoint 和模型均相同的 completed 页面。加密 PDF 的密码从 `PDF_ENGINE_PDF_PASSWORD` 读取：

```bash
PDF_ENGINE_PDF_PASSWORD='your-password' pdf-engine process locked.pdf --resume
```

验证已有 JSON：

```bash
pdf-engine validate output/doc_<hash>/document.json
```

每份输入输出：

```text
output/doc_<sha256-prefix>/
├── document.json
├── document.md
├── manifest.json
└── assets/
```

## 页面预检与路由

有可用原生文字层的 PDF 先走本地解析。扫描 PDF 和图片会在不调用 OCR 的前提下检查渲染图的墨迹覆盖、行带、版面列和“横线上下均有内容”的分数候选；出现多个分数候选或复杂版面信号时默认路由 MinerU，其余页面走 PaddleOCR。该图像侧指标是初始工程启发式，不代表公式识别结果或准确率；真实输入上的路由与特征记录保存在 manifest 的逐页 processing 记录中。

## P7 有限样本盲测

按用户最新范围处理 10 份样本：原清单前 9 份，加上用户补充的扫描件。汇总报告位于 `benchmark-results/p7-limited-10/report.json`。本机样本清单与逐文件输出是私有数据，已加入 `.gitignore`；无人工标准答案时准确率不计算。历史 20 份尝试、当前 10 份汇总与阻塞项见 [`docs/benchmark-20-evidence.md`](docs/benchmark-20-evidence.md)。

## OCR 测试基准（OCR_Test_Set_V1）

固定的 10 份 OCR 测试样本集用于比较不同引擎的识别质量：`OCR_Test_Set_V1.zip`（含 samples/、ground_truth/、raw_sources/、metadata/、reports/ 与可复现的下载/构建/校验脚本）。样本 01 是本机个人扫描件，规则要求仅限本地测试环境使用，因此不在 ZIP 内分发，包内提供重建脚本与来源说明（`REGENERATE_LOCAL_SAMPLES.md`）；本地构建树保留完整 10 份。Ground Truth 全部来自数据集官方标注或 PDF 自身文字层，未使用任何 OCR 引擎输出充当参考答案；缺失字段按 unavailable / partial 标记。构建与许可结论见包内 `reports/SAMPLE_AUDIT.md`、`GROUND_TRUTH_AUDIT.md`、`LICENSE_AUDIT.md` 与 `ACCEPTANCE_CRITERIA.md`。

路由规则 1.3.0 将合格原生文字页升级到 MinerU 的阈值设为复杂度 60；0–59 分保留本地 `native_pdf`。扫描页中单个分数线索不再触发结构路由，至少 3 个候选才计入强公式信号。以上是本地路由校准，不代表识别准确率已验证。

## 验收命令

```bash
uv run --offline --python 3.12 ruff check src tests
uv run --offline --python 3.12 pytest -q
uv run --offline --python 3.12 pytest tests/unit -q
uv run --offline --python 3.12 pytest -q tests/unit/test_provider_fixtures.py tests/integration
uv build --offline
```

强制 Fixture 回放（`tests/unit/test_provider_fixtures.py`）与端到端离线测试（`tests/integration/`）**不得 skip**，它们在干净克隆中即可复现真实响应结构的解析结果。

P0–P8 的详细边界以 `docs/` 下锁定任务书为准。PaddleOCR 和 MinerU 的 6 页真实调用已验证；当前 10 份盲测有 3 页为 partial，且缺人工标准答案、账号计费和远端数据策略确认，不能宣称 V1.0 全部验收通过。
