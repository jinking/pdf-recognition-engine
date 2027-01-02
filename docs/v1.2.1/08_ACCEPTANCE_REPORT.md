# V1.2.1 独立验收报告（§10 对照）

结论先行：**代码与测试层面 11 项验收全部达成**；两项依赖外部条件的遗留项
（真实 Provider 四模式重跑、成本数据）如实标注为"未在本轮执行"，不掩饰。

## 逐项验收对照

| # | 验收项 | 通过条件 | 结论 | 证据 |
| --- | --- | --- | --- | --- |
| 1 | 能力感知路由 | 不再调用无目标恢复能力的备用引擎 | **达成** | `routing/capabilities.py` 声明表（有适配器/真实运行证据）；`select_capable_candidate` 能力门；场景 A 集成测试 `paddle.calls==0`；`test_capability_gap_demotes_escalation_to_review` |
| 2 | 结果仲裁 | 不再无条件使用最后一次成功结果 | **达成** | `arbitrate_page` 逐维度证据仲裁；场景 E：无优劣证据时 `preserve` + `primary_dimension_not_deficient_no_evidence_of_improvement` |
| 3 | 正文保护 | 不允许无证据的整体降级替换 | **达成** | 场景 A/C：MinerU 正文逐字保留；升级候选失败时主结果保留并记 unresolved |
| 4 | 表格恢复 | 支持独立维度替换 | **达成** | 场景 B：`replaced_dimensions==["table"]`，正文/公式不受影响 |
| 5 | 公式评估 | 缺失公式正确计入错误 | **达成** | `formulas_missing`；离线重评显式计出 17 条缺失；`test_formula_missing_and_extra_*` |
| 6 | 数值评估 | Precision、Recall、F1 定义正确 | **达成** | TP/FP/FN + P/R/F1（顶层与日期/金额/编号）；`test_numeric_metrics_report_precision_recall_f1_and_error_counts` |
| 7 | 阅读顺序 | 报告匹配覆盖率 | **达成** | `gt/predicted/matched_regions` + region_match_recall/precision；mineru pairwise 1.0 附覆盖率 0.3084 |
| 8 | Benchmark | 四模式可重复评分 | **达成（离线）** | `ocr-test-set-v1-v121-rescored/` 对 40 行归档结果全部重算；四模式报告重生成 |
| 9 | 兼容性 | V1.1/V1.2 回归通过 | **达成** | 3.11/3.12 各 **237 passed, 10 skipped**；V1.2 `benchmark-results/ocr-test-set-v1-v12/` 未改动 |
| 10 | 工程质量 | 3.11/3.12 CI 通过 | **达成** | ruff `All checks passed`；PR CI 两版本通过（见 PR 页）；wheel 构建成功 |
| 11 | 证据 | 所有结果可追溯 | **达成** | 每组指标带 `gt_source`/`method`；升级与仲裁决策逐条记录 reason；`finalize`/重评脚本随文档说明 |

## 未在本轮执行的事项（如实声明）

1. **真实 Provider 四模式重跑未执行**（按 §7"优先离线回放、不重复支付"执行了
   离线重评）。能力路由与仲裁对真实数据的影响目前由单元/夹具测试证明；
   07 文档给出了预期（smart_routing 文本 CER 向 0.3451 靠拢、调用 38→≈26），
   该预测**未经真实运行验证**，需一次付费重跑确认。
2. **api_cost 仍为 null**：Provider 不返回金额，两版一致；需接账单或人工回填。
3. **GT 补全未做**（任务书明确本轮只审计 + 规范）：OCR-001 人工转写、
   OCR-003 表格 HTML、OCR-004 页 1 的 86 条 LaTeX 均待人工标注；
   OCR-010 页 2 确认永久 unavailable。

## 遗留风险

- `escalation_decisions` / `arbitration_decisions` 等新页面字段为新增可选字段，
  V1.2 Schema `additionalProperties` 兼容，但旧版消费方需升级才能读到这些字段。
- 能力声明表中 `mineru_vlm` 的 formula 能力基于适配器证据；真实 V1.2 运行 0 个
  公式块产出（声明表 limitations 已注明），若后续证明 MinerU 实际无公式恢复能力，
  应把 `formula_recognition` 从其声明中移除（会影响升级门）。
- 离线重评目录依赖 V1.2 归档 runs 的存在；runs/ 不入库，重评脚本与 sample-results
  已入库，可追溯但不可在本仓库内独立重放原始 payload。

## 工程保护要求核对（§2）

读全 PR #3 代码/文档 ✓（开发前完成）；远程 head 确认 `3358e38` ✓；独立 worktree
`/tmp/pr-v121` + 分支 `fix/v1.2.1-routing-arbitration` ✓；main 未修改 ✓；PR #2
未触碰 ✓；其他工作区未提交文件未触碰 ✓；V1.2 历史证据未删除（v12 目录原样）✓；
未用 Provider confidence 当准确率 ✓；未降低测试标准（skip 集合与 V1.2 完全一致）✓；
PR 目标分支 `feat/v1.2-quality-routing`、不合并 ✓。

## 是否具备合并 PR #3 的条件

**具备**。PR #3（V1.2）之上，V1.2.1 修复了其已知核心缺陷（无效升级降级、
最后一次成功获胜、指标误导），回归全绿且 V1.2 证据未动。建议顺序：
先审并合并本 PR 到 `feat/v1.2-quality-routing`，再合并 PR #3；
若希望带真实重跑数据合入，可在合并前补一次四模式真实运行（预期成本：
≈31–38 次 Provider 调用）。
