# V1.2.1 Ground Truth 质量审计（§6）

审计范围：OCR-001、OCR-003、OCR-004、OCR-010（任务书指定），并结合全部 10 个样本的
`ground_truth_source` 审查循环验证风险。本轮**只做审计与标注规范**，不伪造任何 GT；
私人扫描件（OCR-001 原始图像）仍不入公开仓库。

数据来源：`OCR_Test_Set_V1/ground_truth/NN/annotation_status.json`（每样本的
`ground_truth_status` / `ground_truth_source` / `coverage` / 页级 `annotation_status`），
读取自本地完整构建目录（数据集不入库，基准 manifest 通过相对路径引用）。

## 1. 逐样本审计

### OCR-001（中文扫描件，6 页）— status: unavailable

- 缺失标注：文本转写、布局、表格、公式全部缺失；只有页面几何与图像
  （`raw_sources/original_images/01_scan/`）。
- 是否需要人工逐页转写：**是**。仓库已提供
  `ground_truth/01/transcription_worksheet.json` 转写工作单，`hard_rule` 明确
  "OCR 引擎输出绝不能被粘贴为 ground truth"。
- 补充要求：人工逐页转写正文（含简繁/标点规范）；表格结构建议按 HTML 行列标注；
  本样本当前**不参与任何准确率排名**（报告中恒为 `not_available`）。

### OCR-003（复杂表格页，1 页）— status: partial

- 来源：Marmot Table v1.0 官方标注（独立于被评测引擎 ✓）。
- 缺失标注：region 级布局齐全，但 **text.json 的 text_blocks 无文本参考**、
  表格只有 bbox 没有 HTML 结构。
- 循环验证检查：无 — 标注来自 Marmot 数据集，与被测 PDF 页自身的文字层无关。
- 补充要求：(a) 表格 HTML 结构标注（行列/合并单元格），使
  `has_table_structure_reference` 成立；(b) 若需文本 CER，人工补充正文转写。
  当前表格组状态为 `partial`（结构比率不可算），不参与表格排名。

### OCR-004（数学公式，2 页）— status: partial

- 来源：页 1 = Marmot Math v1.0 官方公式标注（86 个公式 region + bbox）；页 2 =
  OmniDocBench 官方标注（5 个公式带 LaTeX）。
- **循环验证风险（重点）**：页 1 的"公式可读文本"取自 **PDF 自身文字层**。
  该文字层对 `native_only` 模式不是独立参考——原生提取引擎读的正是同一文字层，
  文本类指标在该页天然趋近完美，构成循环验证。对扫描/OCR 引擎无此问题
  （它们读不到或不可信该文字层）。
- 公式 LaTeX 标注：页 1 的 86 个公式**无 LaTeX**（只有字符级字号与文字层文本），
  是否需要人工 LaTeX 标注：**是**（如需公式精确匹配率参与排名）。页 2 的 5 个
  LaTeX 标注可用；当前全数据集 `formulas_with_latex = 17`（页 2 的 5 条 +
  OCR-009 的 12 条）。
- 补充要求：页 1 公式人工 LaTeX 化，或将页 1 公式固定排除在精确匹配之外
  （当前实现即如此：`formulas_without_latex` 计数、不参与比率）。

### OCR-010（混合页面，3 页）— status: partial

- 来源：页 1 = 样本 02 页 1 文字层；页 3 = 样本 07 页 1 XFUND 实体标注；
  **页 2 = 样本 01 页 3 的扫描图，无任何参考**（`annotation_status: unavailable`）。
- 页 2 是否确实无法获得有效参考：**是** — 该页是 OCR-001 私人扫描的一部分，
  无公开标注、无可靠文字层；只能通过人工转写补全（转写件同样不得上传公开仓库，
  除非完成去隐私审查）。
- 循环验证风险：页 1 参考来自样本 02 文字层，对 native_only 是循环参考
  （同 OCR-002 的结论）；页 3 的 XFUND 标注独立于引擎 ✓。
- 当前实现：页 2 被排除在评分外（`pages_unavailable`），页 1/3 正常计分。

## 2. 全数据集来源与循环验证总表

| 样本 | 状态 | GT 来源 | 独立于被测引擎？ | 循环验证风险 |
| --- | --- | --- | --- | --- |
| 01 | unavailable | 无 | — | —（不评分） |
| 02 | source_verified | PDF 自身文字层 | **native 模式下否** | 高（native_only 的 CER 优势是循环的） |
| 03 | partial | Marmot Table v1.0 | 是（布局/表格）；文本缺失 | 低 |
| 04 | partial | Marmot Math v1.0 + OmniDocBench | 公式 bbox 是；页 1 公式文本取自文字层 | 中（页 1 文本类指标循环） |
| 05 | source_verified | OmniDocBench demo 标注 | 是（第三方人工/半自动标注；demo 导出未人工复核） | 低（标注质量依赖 OmniDocBench） |
| 06 | source_verified | OmniDocBench demo | 是 | 低 |
| 07 | source_verified | XFUND v1.0 zh | 是 | 低 |
| 08 | source_verified | OmniDocBench demo（手写页） | 是 | 低（手写 GT 质量需抽查） |
| 09 | partial | OmniDocBench demo 变换到 90° 旋转 | 是 | 低 |
| 10 | partial | 02 文字层 / 无 / XFUND | 页 1 循环（native）、页 2 无、页 3 是 | 中 |

## 3. 结论与标注规范

1. **禁止用任一 OCR Provider 的输出充当金标准**：当前 10 个样本无一违反
   （所有来源为公开数据集标注或 PDF 文字层），实现层面也从不把引擎输出写回 GT。
2. **PDF 文字层作为 GT 的循环验证**：文字层是"原生文本提取"这一能力的被测对象本身。
   规范：文字层参考只可用于评分扫描/OCR 引擎；凡出现 `native_only` 与 OCR 引擎的
   文本对比，且参考来源为文字层时，必须在报告中标注
   `circular_for_native_text_extraction=true`（07 文档已标注）。
   彻底解法是对 OCR-002 等文字层页做一次独立人工校对样本（抽 2–3 页即可）。
3. **OCR-001**：人工逐页转写（工作单已就绪）；产物不得上传公开仓库。
4. **OCR-004 页 1**：人工 LaTeX 标注（86 条）或维持"排除在精确匹配外"的现状。
5. **OCR-010 页 2**：确认无法获得有效参考，永久标记 unavailable（当前实现正确）。
6. 指标层面兜底（本轮已实现）：缺标注 → `not_available`/`partial` + `gt_source` +
   `unavailable_reason`；全零并列不选最佳引擎；Provider confidence 永不入指标。
