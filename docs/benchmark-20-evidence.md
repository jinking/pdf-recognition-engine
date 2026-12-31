# 20 份真实文件盲测运行记录（P7）

运行日期：2026-12-31。清单：本地忽略跟踪的 `benchmarks/manifest-20.local.json`。
最终修正版原始逐文件 JSON 位于本地忽略跟踪目录 `benchmark-results/p7-20-final/raw/`，机器汇总为
`benchmark-results/p7-20-final/report.json`。这些结果保留在当前工作区，避免提交个人文件路径和文档识别内容。

## 样本与方法

- 样本数：20 份真实 PDF，共 206 页。
- 来源：用户授权的本机 Downloads 目录。清单记录每份文件的本地路径和抽样备注。
- 固定规则：文件名包含教育/练习相关关键词、4 至 20 页、文件不加密；在候选中按文件 SHA-256 排序取前 20 份。选样没有读取识别结果或标准答案。
- 当前执行版本：路由规则 `1.0.0`、预检特征 `1.0.0`、渲染 DPI 200。
- 本次没有向云端提交页面：进程环境中无 PaddleOCR token 和 MinerU API key。
- 标准答案尚未提供，因此 CER、数字准确率、表格结构、阅读顺序、公式准确率和路由准确率均未计算。

## 运行结果

| 指标 | 结果 |
|---|---:|
| 文档 | 20 |
| 页面 | 206 |
| 最终路由为本地 PyMuPDF | 131 |
| 最终路由为 PaddleOCR 普通 OCR | 66 |
| 最终路由为 MinerU VLM | 9 |
| 页面 completed / partial / failed | 6 / 125 / 75 |
| 页面记录覆盖率 | 100%（206/206） |
| 全部处理尝试（含本地） | 397 |
| 凭据阻塞的 Provider 尝试 | 266 |

路由计数描述最终页面路由；397 次处理尝试中有 131 次本地 PyMuPDF 尝试，其余 266 次云端 Provider 尝试因凭据缺失被阻塞。所有尝试都保留在每页的 `processing_attempts` 中。
所有页面都有状态，没有从汇总中移除失败项。`partial` 和 `failed` 是实测输出，不能视为准确率通过。

## 当前图像路由版本的重跑记录

密钥已配置后，以默认路由重新执行同一清单，结果单独保存到
`benchmark-results/p7-20-raster-route/report.json`。当时使用预检特征 `1.1.0` 和路由规则
`1.1.0`；后来预检 `1.2.0` 排除页眉和页脚区域的列投影，路由 `1.2.0` 把 20–29 分的中等
图像布局信号改送 Paddle Structure。没有因这两次本地规则变更而重发云端任务。

当时实际决策为 MinerU 185 页、Paddle 普通 OCR 15 页、本地 PyMuPDF 6 页。对该次运行已保存的
`1.1.0` 特征应用最终 `1.2.0` 路由规则，离线结果为 MinerU 185 页、Paddle 普通 OCR 9 页、Paddle Structure 6 页、
本地 PyMuPDF 6 页；这 6 页的 20–29 分中等结构信号会走 Paddle Structure。

云端阶段在当前受限网络执行环境中未完成：记录了 200 次 MinerU `network_error` 和 15 次 Paddle
`submission_ambiguous`。20 份 / 206 页均留有显式页面状态，但仅 6 页本地解析完成，125 页为
`partial`、75 页为 `failed`。由于 15 次 Paddle 提交状态不确定，没有自动重放这些请求。此运行
不是云端准确率结果，也没有人工标准答案。

## 用户缩小范围后的 10 份最终样本集

用户要求限制为 10 份，并补充一份特殊扫描件。最终集合由原清单前 9 份和补充件组成；汇总报告
位于 `benchmark-results/p7-limited-10/report.json`，记录清单位于
`benchmark-results/p7-limited-10/manifest.local.json`。此前原清单第 10 份的 MinerU 请求被中断，
远端状态未知；未重试，也未算入最终集合。

| 指标 | 结果 |
|---|---:|
| 样本 / 页面 | 10 / 88 |
| completed / partial / failed | 85 / 3 / 0 |
| 初始路由：MinerU / Paddle 普通 OCR / 本地解析 | 83 / 3 / 2 |
| Provider 尝试：MinerU 成功 / Paddle 成功 / MinerU 失败 | 80 / 3 / 3 |
| MinerU 失败代码 | `upload_ambiguous` 2 次；`network_error` 1 次 |
| Schema 校验失败 | 0 |

补充的 1 页扫描件走 MinerU 并成功，输出 11 块（2 heading、7 paragraph、1 table、1 footer）和 2 个资源；
它的规范 JSON、Markdown 和 manifest 保存在 `benchmark-results/p7-limited-10-supplement/raw/`。
人工标准答案未提供，因此准确率未计算。3 个 MinerU 失败页均留为 partial，没有自动重放。

## P7 验收结论

用户限定的 10 份样本已完成处理并保存逐样本结果，页面覆盖约束通过。人工标准答案未提供，准确率
无法计算；3 页 partial 且原清单第 10 份请求状态不确定，因此 P7 仍不能判定为完整通过。该样本集
也不是任务书原始 100 份分层基准的替代品。
