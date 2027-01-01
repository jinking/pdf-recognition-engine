# P8 稳定性验收记录

运行日期：2026-12-31。此记录区分本地可复现结果和受外部账号阻塞的 Provider 稳定性。

## 本地验收

| 检查 | 结果 |
|---|---|
| 单元与集成用例 | 57 passed；包括 PDF/图片输入、图像侧预检、Provider 结果映射、MinerU v2 嵌套内容解析、schema、路由、一次升级、续跑缓存、重试、并发闸门、Provider IP 放行名单和输出安全 |
| 静态检查 | `uv run --offline --python 3.12 ruff check src tests` 通过 |
| 锁文件 | `uv lock --check --offline` 通过 |
| 源码与 wheel | `uv build --offline` 成功；wheel 内含 CLI、benchmark 和 JSON Schema |
| wheel 安装检查 | 将 wheel 离线装入独立 target 后，使用打包内 schema 校验示例 JSON 通过 |
| CLI | `pdf-engine --help` 可用；`pdf-engine validate examples/document.sample.json` 返回 valid |
| 真实文件页记录 | P7 最终限定集 10 份、88 页；85 页 completed、3 页 partial、0 页 failed |

PyMuPDF 绑定在 Python 退出时会发出 SWIG 类型弃用警告；测试结果仍通过。此警告来自当前 PyMuPDF 构建，不影响本工程输出校验。

## P8 机制

- 每页完成后原子写入 JSON、Markdown 和 manifest checkpoint。
- `--resume` 只复用成功页，并校验输入页哈希、预检版本、engine 版本、路由与候选升级的 endpoint/model/API 版本指纹。
- provider 请求共享进程级并发限制及最小间隔，默认最大并发 1、间隔 0.2 秒。
- 可重试的超时、429 和 5xx 错误执行有限指数退避；认证错误、格式错误等非瞬时错误不循环重试。
- 已接受但结果不确定的提交/上传请求不会自动整任务重放；轮询阶段在原 task/batch 上恢复，避免同一页面创建重复云任务。
- 结构化处理记录包含错误代码和响应哈希，不写入密钥；配置对象 repr 和运行 manifest 只包含凭据是否已配置，不含凭据值。
- CLI 批量处理按文件独立继续；单页失败保留在结果中，其他页不丢失。
- Provider 返回的上传/下载 URL 必须解析为公共 HTTPS 地址，并将连接固定到已校验 IP；拒绝重定向。结果流有字节上限，MinerU ZIP 有条目数、展开大小与压缩比上限。本机使用 fake-IP DNS 时，可显式允许 `198.18.0.0/15`；RFC1918、其他保留地址、回环、链路本地地址与内置 NAT64/Teredo/6to4 阻断仍拒绝。网络策略由 `Settings` 解析后显式传入校验器。
- JSON、Markdown、manifest、benchmark 原始结果和资源以用户私有文件权限写入；Markdown 对识别文本进行 HTML 转义。

## 云端阻塞

两个 Provider 均完成过真实调用：PaddleOCR 在 6 页扫描件上 6/6 页成功（`PP-OCRv6`），
MinerU 在同一文件上 6/6 页成功（`vlm`）。这次 MinerU 是强制对照基线；升级图像侧路由后，
本地预检确认同一 6 页卷默认 6/6 选择 MinerU，但没有重发云端任务。

按用户最新范围，P7 最终样本集限制为 10 份：原清单前 9 份加 1 份新增扫描件，共 88 页。
85 页 completed、3 页 partial、0 页 failed；当前规则的初始路由为 MinerU 83 页、Paddle 普通 OCR
3 页、本地解析 2 页。10 份文档均通过 JSON Schema 校验。报告位于
`benchmark-results/p7-limited-10/report.json`，人工 ground truth 未提供，准确率未计算。

10 份样本中的 3 页 partial 来自 MinerU 的 2 次 `upload_ambiguous` 和 1 次 `network_error`。
原 20 份清单的第 10 份在用户缩小范围前，刚好中断于 MinerU 请求中；远端状态不确定，未重试、
也未算入最终 10 份报告。账号额度与计费、远端结果保留/删除能力、长时间限流与恢复行为仍未确认，
保持 `BLOCKED_EXTERNAL_CONFIGURATION`。

## 总体阶段状态

| 阶段 | 状态 | 证据/阻塞 |
|---|---|---|
| P0 | 部分完成 | 独立工程、依赖锁和 API 参数核验完成；Provider 连通性已验证，额度、计费与数据策略仍待账号确认 |
| P1 | 通过本地验收 | 本地拆页、哈希、渲染、PyMuPDF 与 pdfplumber 路径有用例 |
| P2 | 通过本地验收 | 非 OCR 原生与图像特征、特征来源和未实现项可追溯 |
| P3 | 实现完成，真实调用已验证 | PaddleOCR Provider、转换单测与真实 token 调用均完成；账号额度与计费仍未确认 |
| P4 | 实现完成，真实调用已验证 | MinerU v4 Provider、v2 嵌套解析单测与真实 API key 调用均完成；远端删除能力仍未确认 |
| P5 | 本地验收通过 | JSON Schema、JSON 派生 Markdown、逐页状态通过 |
| P6 | 本地验收通过 | 预检/路由版本 `1.3.0` 收紧了扫描页分数线索并提高合格原生文字页的 MinerU 升级阈值；生成夹具覆盖 native/text OCR/structure 三条初始路由。启发式仍未由人工识别准确率校准 |
| P7 | 部分完成 | 10 份 / 88 页报告已留存，85 completed、3 partial；无人工 ground truth，另有 1 次不纳入报告的请求状态不确定 |
| P8 | 本地机制通过，云端验收仍受限 | 本地并发、重试、缓存、续跑、构建与 CLI 检查通过；10 份云端运行有 3 页 Provider 不确定失败 |

因此当前工程可复现安装与运行，但不能判定任务书定义的完整 V1.0 验收通过。
