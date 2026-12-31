# PDF Recognition Engine V1.1

独立的 PDF 和图片页面识别工程。输入 PDF、PNG、JPG/JPEG、TIFF/TIF 或 WEBP；按页预检、路由并输出 schema 校验后的 JSON、由 JSON 生成的 Markdown 和运行 manifest。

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

## 验收命令

```bash
uv run --offline --python 3.12 pytest tests/unit -q
uv run --offline --python 3.12 ruff check src tests
uv build --offline
```

P0–P8 的详细边界以 `docs/` 下锁定任务书为准。PaddleOCR 和 MinerU 的 6 页真实调用已验证；当前 10 份盲测有 3 页为 partial，且缺人工标准答案、账号计费和远端数据策略确认，不能宣称 V1.0 全部验收通过。
