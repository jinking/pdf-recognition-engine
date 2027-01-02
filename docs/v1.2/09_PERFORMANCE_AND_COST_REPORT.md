# V1.2 性能与成本报告

- 数据来源：`benchmark-results/ocr-test-set-v1-v12/report.json` 的 `mode_summaries.*.metrics.performance` 与 `sample-results/<sample>/<mode>.json`
- 口径：`page_seconds = 全部文档 wall-clock 总和 / 总页数`；`provider_calls` = `processing_attempts` 中非本地（非 pymupdf/pdfplumber）尝试数；`api_cost` 仅在 Provider 返回 `cost` 时求和，否则 `null` 且 `cost_known=false`；`escalation_count` = `routing_trace.escalations` 总数；`cache_hits` = `route_decision.reason` 含 `Reused completed page` 的页数（本次 `--resume` 只复用已完成的整份样本结果，缓存命中为 0）。

## 1. 汇总（10 样本 / 31 页）

| 指标 | native_only | paddle_only | mineru_only | smart_routing |
| --- | --- | --- | --- | --- |
| 文档数 | 10 | 10 | 10 | 10 |
| 总页数 | 31 | 31 | 31 | 31 |
| 总文档耗时（s） | 78.083 | 946.591 | 705.777 | 747.183 |
| 文档均时（s） | 7.81 | 94.66 | 70.58 | 74.72 |
| 页均时（s） | **2.5188** | 30.5352 | 22.7670 | 24.1027 |
| Provider 调用数 | 0 | 31 | 31 | 38 |
| 调用/文档 | 0 | 3.1 | 3.1 | **3.8** |
| 升级次数 | 0 | 0 | 0 | **15** |
| 升级/文档 | 0 | 0 | 0 | 1.5 |
| 缓存命中（页） | 0 | 0 | 0 | 0 |
| `api_cost` | 0.0 | **null** | **null** | **null** |
| `cost_known` | true | **false** | **false** | **false** |
| 文档结果（completed/partial/failed） | 1/9/0 | 9/1/0 | 9/0/1 | 10/0/0 |

## 2. 成本可获取性（关键限制，不可当作 0）

- `native_only` 的 `api_cost=0.0`、`cost_known=true`：没有任何 Provider 调用，成本确为 0。
- `paddle_only`、`mineru_only`、`smart_routing` 的响应中均未返回计费金额字段（所有 Provider attempt 的 `cost` 为 `null`）：引擎按设计输出 `api_cost=null`、`cost_known=false`，并统计 `unknown_cost_attempts`。**没有用单价估算值或 0 填充**，因为单价、计费阶梯、免费额度与失败任务是否计费均未核实，估算会制造虚假结论。
- 要让成本指标可验收，需要接入供应商账单/用量接口或人工对账回填；在此之前只能报告调用次数（确定性计数）而不能报告金额。

## 3. 耗时与调用次数的解读

- **墙钟时间受本机环境影响很大**：基准长跑（`onJOb1`）从 2027-01-02 05:36 运行至 15:14 CST（约 9.6 小时），期间系统负载平均值一度 30–45（1 分钟值），并发生系统睡眠；单页/单文档耗时包含排队、网络、机器负载与睡眠时间，不能代表引擎在空闲机器上的性能。`paddle_only` 中 OCR-005 一页耗时 286s、OCR-002 `paddle_only` 重跑 12 页耗时 221.7s 都是这类外部因素叠加的结果。
- 可复现的确定性指标是调用次数与升级次数：`smart_routing` 38 次 Provider 调用（10 页单次调用 + 13 页两次调用 + 2 个 `mixed` 页各 1 次调用；6 页 `native_pdf` 无调用），比 `paddle_only`/`mineru_only` 的 31 次多 7 次（+22.6%）；升级 15 次全部由 `quality_below_bar` 触发（transport/invalid 均为 0），升级链为 `mineru_vlm→paddle_text_ocr` 7、`mineru_vlm→paddle_structure` 5、`native_pdf→mineru_vlm` 2、`paddle_structure→mineru_vlm` 1。
- 页均时排序：native（2.52s）< mineru（22.77s）< smart（24.10s）< paddle（30.54s）。smart 比 mineru 高 5.9%（+1.34s/页），与其多出的 7 次 Provider 调用方向一致，但在本机噪声下不宜当作精确性能结论。
- 缓存命中为 0 是基准运行方式决定：`benchmark_v12.run_benchmark(resume=...)` 的续跑粒度是"样本+模式整行"，不会在同一模式内命中页级缓存；页级缓存（`--resume` 单文档续跑）能力由引擎的 checkpoint/`Reused completed page` 路径测试覆盖（`tests/unit/test_stability.py`、`tests/unit/test_engine_v11_pipeline.py`），但本次四模式基准没有产生命中。

## 4. 结论

1. 在本次可测范围内，`native_only` 最快且零成本；`mineru_only` 与 `paddle_only` 每页均需一次 Provider 调用；`smart_routing` 因质量升级策略产生 15 次额外升级、38 次调用，耗时略高于 mineru，**尚未体现成本节省**。
2. **金额成本目前不可得**（`cost_known=false`），任何"smart routing 节省 xx% 成本"的说法在本数据上都没有依据。
3. 真实性能验收需要在空闲机器上用固定并发、固定数据集复测，并配合供应商账单口径。
