# V1.2 智能路由评估报告

- 规则版本：`ROUTING_RULES_VERSION = 1.4.0`；质量策略版本：`QUALITY_POLICY_VERSION = 1.0.0`
- 数据来源：`benchmark-results/ocr-test-set-v1-v12/routing-analysis.json`、`report.json`、`sample-results/*/smart_routing.json`
- 结论先行：**V1.2 的路由/质量评估/升级机制按设计工作（全部 10 个样本完成、失败有分类、升级有界、可解释），但在本数据集上 `smart_routing` 未超过最佳单引擎 `mineru_only`，不能宣称识别质量提升。**

## 1. 路由分布与升级概况（10 样本 / 31 页）

| 指标 | 数值 |
| --- | --- |
| `RoutePlan.primary` 分布（初始计划，页） | `mineru_vlm` 20、`native_pdf` 8、`paddle_text_ocr` 2、`paddle_structure` 1 |
| 页面最终 `route` 分布（升级后记录为最后一次尝试的路由，页） | `mineru_vlm` 9、`paddle_text_ocr` 9、`paddle_structure` 5、`native_pdf` 6、`mixed` 2 |
| 升级链（`routing_trace.attempted_routes`） | `mineru_vlm→paddle_text_ocr` 7、`mineru_vlm→paddle_structure` 5、`native_pdf→mineru_vlm` 2、`paddle_structure→mineru_vlm` 1 |
| `escalation_count` | 15（平均 1.5 次/文档） |
| 失败类型计数（smart_routing） | `transport_or_service` 0、`invalid_result` 0、`quality_below_bar` 30（计数口径见下） |
| Provider 调用数 | 38（单引擎强制模式：paddle 31、mineru 31；native 0） |
| 文档结果 | completed 10 / partial 0 / failed 0（单引擎：native 1/9/0，paddle 9/1/0，mineru 9/0/1） |
| 需人工复核页 | 21 / 31（native 31、paddle 20、mineru 22） |

说明：`failure_type_totals` 的 `quality_below_bar=30` 对应 15 次升级流程中"首次质量不达标 + 升级后仍不达标/受限"两类记录，不是 30 个独立页面；15 次升级覆盖 15 个页面（其中 14 个最终仍需复核，OCR-008 第 1 页升级后通过）。每页 Provider 调用次数不超过 2（`MAX_PROVIDER_ATTEMPTS_PER_PAGE=2`），没有出现无限重试或引擎间循环调用；所有页面达到预算上限后保留失败/复核状态，没有页面被静默丢弃。

## 2. 与最佳单引擎对比（q5，`smart_routing_vs_best_single_engine`）

| 能力（指标） | smart_routing | 最佳单引擎（值） | 优势值 | 是否更优 |
| --- | --- | --- | --- | --- |
| 文本（CER，越低越好） | 0.6391 | mineru_only（0.3451） | -0.2940 | 否 |
| 表格（单元格准确率） | 0.3596 | mineru_only（0.5351） | -0.1754 | 否 |
| 公式（精确匹配率） | 0.0000 | native_only（0.0000，并列 0） | 0.0000 | 否（无有效判别） |
| 阅读顺序（pairwise） | 0.7696 | mineru_only（1.0000） | -0.2304 | 否 |
| 坐标（BBox F1） | 0.3221 | native_only（0.3324） | -0.0102 | 否 |

其他聚合指标：数值字段准确率 smart 0.4073（最佳 paddle 0.7807）；文本完整率 0.6615（最佳 mineru 0.6958）；BBox 平均 IoU 0.8662（native 0.9933）。

## 3. 质量决策与人工复核分布（q7）

按样本统计 `smart_routing` 需要人工复核的页数（共 21 页）：

| 样本 | 需复核/总页 | 主要质量原因 |
| --- | --- | --- |
| OCR-001 中文扫描件 | 2/6（第 2、4 页） | 预检检测到公式候选（9 条/3 条）但未恢复公式块（hard failure，升级后仍不达标） |
| OCR-002 原生文本 | 12/12 | 第 1、4、5、8、10 页表格/公式候选未恢复或表格块为空；第 3、10 页公式候选未恢复；第 2、6、9、11、12 页为原生文本页 warning（控制字符、空单元格、多栏阅读顺序未验证，原生文字保护不升级） |
| OCR-003 复杂表格 | 1/1 | `mineru_vlm` 输出仅结构块无文本、2 个表格单元格为空（warning） |
| OCR-004 数学公式 | 2/2 | 第 1 页 54 条、第 2 页 5 条公式候选未恢复（hard failure）；第 1 页另有多栏阅读顺序 warning |
| OCR-005 双栏学术论文 | 1/1 | `paddle_text_ocr` 多栏布局阅读顺序未能验证（warning） |
| OCR-006 模糊中文教材 | 1/1 | `paddle_text_ocr` 多栏布局阅读顺序未能验证（warning） |
| OCR-007 中文表单 | 1/2（第 2 页） | 4 条公式候选未恢复；2 栏页块未按列排序 |
| OCR-008 手写混合文档 | 0/2 | 第 1 页由 `paddle_structure` 升级到 `mineru_vlm` 后质量通过（accept），第 2 页首次即通过 |
| OCR-009 旋转排版文档 | 0/1 | 路由到 `paddle_text_ocr` 后完成且质量通过 |
| OCR-010 混合页面 | 1/3（第 1 页） | 表格候选未恢复 + 多栏阅读顺序/无 bbox 坐标 warning |

合计 21 页需复核，低于 `mineru_only` 的 22 页、`native_only` 的 31 页，高于 `paddle_only` 的 20 页。复核清单（含每页路由、质量状态、推荐动作、硬失败、警告、升级次数、失败类型、Provider 调用数）保存在 `routing-analysis.json.pages_needing_review` 与 `report.json.answers.q7_pages_needing_human_review`。

关键观察：
- OCR-002 的 12 页全部进入复核：其中第 2、6、9、11、12 页路由为 `native_pdf`，输出保留原生文字层，即使有多栏阅读顺序/空单元格 warning 也按"原生文字不得被低质量 OCR 覆盖"策略不升级、只标记复核；其余页（`paddle_structure`/`mixed`）多为表格/公式候选未恢复的 hard failure，升级后仍不达标。原生文字保护是设计预期行为，但 12/12 页复核说明当前 native 页的 warning 触发面偏宽（含"多栏布局未能验证"这类普遍告警）。
- OCR-002 第 1 页表格 hard failure 触发了 1 次升级，升级后仍不达标 → `review`。说明当前 `ESCALATION_CAPABILITIES` 对"表格候选未恢复/公式候选未恢复"类 hard failure 没有可用的二次候选之外的手段，质量门禁能发现问题但不能自动修复。

## 4. 本数据集上 smart_routing 未优于单引擎的原因分析（基于实测）

1. **计划层没有偏向 Paddle，问题出在升级层**：`RoutePlan.primary` 把 20/31 页规划给 `mineru_vlm`、8 页 `native_pdf`、仅 3 页交给 Paddle；但 15 次升级中有 12 次是 `mineru_vlm→Paddle`（7 次→`paddle_text_ocr`、5 次→`paddle_structure`），由 MinerU 页面上的表格/公式候选未恢复、表格块为空等 hard failure 触发。Paddle 在这些页面同样未能恢复表格结构，且其文本 CER（0.7053）明显高于 MinerU（0.3451）；升级把原本文本更好的 MinerU 输出换成了更差的 Paddle 输出（页面最终 `route` 即为升级后最后一次尝试），直接拉低 `smart_routing` 的文本 CER/完整率、表格与阅读顺序。
2. **升级只会"换引擎"不会"修内容"**：15 次升级全部由 `quality_below_bar` 触发，但升级候选能力有限，且受 `MAX_PROVIDER_ATTEMPTS_PER_PAGE=2`、`MAX_ESCALATIONS_PER_PAGE=1` 约束，升级后仍不达标就只能 `review`；没有出现 transport/invalid_result 触发的升级（本轮 smart_routing 中两者均为 0）。
3. **质量策略倾向保守复核**：原生文字保护策略让带 warning 的原生页只复核不升级；同时 `decide_action` 对 hard failure 在无可用 fallback 或预算耗尽时给 `partial/review`。最终复核页数（21）仅比 `mineru_only`（22）少 1 页，且是因为 OCR-008 第 1 页升级成功，不是质量普遍更好。
4. **Provider 调用与耗时增加**：38 次调用比单引擎多 7 次（+22.6%），页面均时 24.10s 也高于 `mineru_only` 的 22.77s（+5.9%）；本机高负载会让该差值噪声较大，但调用次数是可复现的确定性计数。

## 5. 已按设计验证的路由行为（有测试与真实运行证据）

| 机制 | 证据 |
| --- | --- |
| 传输失败同 Provider 重试 | `test_transport_failure_retries_the_same_provider_then_succeeds`；真实运行：Paddle 队列满 HTTP 400 修复后按可重试传输错误处理，OCR-002 `paddle_only` 重跑从 12 页全失败变为 11/12 页完成、仅第 6 页因 `submission_ambiguous` 失败（不自动重复提交） |
| Provider 返回无效结果单独分类并切换 | `test_invalid_result_escalates_and_preserves_all_attempts`；真实运行：OCR-009 `mineru_only` 收到 665KB 原始 zip 但 0 个 Region → `provider_partial_result`，记为 `invalid_result` 失败并保留原始响应 |
| 质量不达标后升级一次且保留历史 | `test_quality_failure_after_successful_primary_escalates_once`；真实运行：smart_routing 15 次 `quality_below_bar` 升级，每页最多 2 次 Provider 调用 |
| 禁止引擎循环/无限调用/预算耗尽即停 | `test_provider_cycle_is_forbidden_and_attempts_are_bounded`；`test_next_escalation_candidate_respects_budget_configuration_and_cycles` |
| 原生文字不被低质量 OCR 覆盖 | `test_native_quality_failure_escalates_without_overwriting_native_text`；OCR-002 原生页保留文字层仅标记复核 |
| 路由可复现 | `ROUTING_RULES_VERSION=1.4.0`、`QUALITY_POLICY_VERSION=1.0.0`、`benchmark_policy_version=1.0.0` 均写入报告，四模式输入相同 |

## 6. 结论与建议（需要人工决策）

- **结论**：本版路由/质量门禁**工程上达标**（可解释、有界、失败保留、可追溯），但**识别质量上未证明优于单引擎**；按任务书要求，不宣称提升，`routing` 阈值需在开发集上重新校准。
- **建议的后续校准方向（需人工确认后再改代码/阈值）**：
  1. 重新校准 `route_page` 的页面类型阈值，并在**升级策略**上避免"降级替换"：当 `mineru_vlm` 页面仅因表格/公式候选未恢复而 hard failure、而下一候选 `paddle_text_ocr`/`paddle_structure` 并不具备对应恢复能力时，应保留原引擎输出并标记 `review`，而不是用文本质量更差的 Paddle 输出覆盖（本轮 12 次此类升级是 `smart_routing` 落后的主因）；
  2. 为表格/公式类 hard failure 增加真正的第二候选恢复能力（或明确在策略中标注为"仅复核、不可自动修复"）；
  3. 复核原生文本保护策略的 warning 触发范围（当前 OCR-002 的 native 页 12/12 全部复核，"多栏布局未能验证"这类普遍告警触发面过宽）。
- 本次结论仅来自 10 样本 / 31 页的 `OCR_Test_Set_V1` 且大部分是 `source_verified` 官方标注而非人工金标准；样本量小，任何单指标差异都不应外推为普遍结论。
