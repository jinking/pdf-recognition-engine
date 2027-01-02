# PDF Recognition Engine V1.0 --- 页面路由规范

-   文档状态：初始规则、1.3.0 本地阈值校准；1.4.0 仅追加可执行 RoutePlan 与质量驱动升级层（阈值逻辑未变）
-   版本：V1.0
-   重要说明：阈值属于初始配置，必须通过开发集校准；不得宣称为已验证的准确率边界。

## 1. 路由目标

对 PDF 的每一页和每张独立图片，选择满足质量要求且成本合理的解析路径。

路由输入是预检特征，路由输出是可追溯的 `route_decision`。

路由器不得： - 根据文件扩展名直接决定模型。 - 将所有 PDF
默认上传云端。 - 将所有复杂页面默认交给同一个 Provider。 - 将 OCR
confidence 等同于真实识别准确率。 - 因单页失败而重新处理整份 PDF。

## 2. 页面处理类型

  页面类型         典型特征                         首选路由
  ---------------- -------------------------------- --------------------------
  原生文字页       文字层完整、解码正常、坐标合理   `native_pdf`
  普通扫描文字页   页面以图片为主、单栏连续文字     `paddle_text_ocr`
  简单表格页       规则行列、固定表单、单层表头     `paddle_structure`
  复杂表格页       多层表头、合并单元格、跨页结构   `mineru_vlm`
  多栏页面         双栏/多栏、阅读顺序不确定        `mineru_vlm`
  公式密集页       数学表达式、上下标、复杂公式     `mineru_vlm`
  图文混排页       图表、图片、正文交错             `mineru_vlm`
  混合页面         原生文字与扫描图像区域共存       区域补充分析或页面级分路

独立图片没有原生 PDF 路径，直接进入图像预检和 OCR 路由。

## 3. 第一关：原生文字层质量

### 3.1 检测特征

-   `extractable_char_count`
-   `replacement_char_ratio`
-   `decode_error_ratio`
-   `valid_text_block_ratio`
-   `out_of_page_bbox_ratio`
-   `overlapping_text_ratio`
-   `duplicate_text_ratio`
-   `image_coverage_ratio`
-   `text_density`
-   `hidden_text_layer_suspected`

### 3.2 原生解析准入

只有在以下条件整体满足时，页面才可走 `native_pdf`： -
能提取到有效文字或明确的非文字内容结构。 - 解码异常未超过校准阈值。 -
文本块坐标合理。 - 没有明显重复文本层。 -
页面内容不是主要由无法提取的扫描图像构成。 - 结构校验未发现重大缺失。

不能只以"是否提取到文字"作为判断依据。

### 3.3 原生页面的结构升级

原生文字可提取，但表格、阅读顺序或复杂布局恢复失败时： 1.
保留已经提取的原生文字。 2. 仅对结构失败页面调用 MinerU。 3. 比较 MinerU
结构与原生文字结果。 4. 保留来源和差异记录。 5. 不把 MinerU
输出无条件覆盖原生文本。

## 4. 第二关：复杂度特征

预检特征分为两个轴：

### A. 文本层可靠性

`native_text_quality`：0～1。

### B. 结构复杂度

`layout_complexity_score`：0～100。

初始评分建议：

  特征                     初始加分
  ---------------------- ----------
  检测到多栏                    +20
  多层表头或合并单元格          +25
  疑似跨页表格                  +25
  公式密集                      +20
  图文混排                      +15
  阅读顺序存在歧义              +20
  多级嵌套区域                  +10

总分截断至 100。

评分只用于辅助路由。以下特征属于强制升级信号： - 跨页表格。 -
多栏且阅读顺序不确定。 - 公式与正文密集交错。 -
复杂图表与文字区域交错。 - PaddleOCR 结构输出无法通过质量验证。

初始候选阈值： - 0～19：普通文字解析候选。 - 20～39：PaddleOCR
结构解析候选。 - 40～100：MinerU VLM 候选。

代码当前按页面来源应用校准阈值（路由规则 1.3.0）：

- 原生文本质量通过：0～59 保持 `native_pdf`；60～100 才升级到 MinerU，且原生文本作为回退保留。
- 原生文本质量未通过：40～100 使用 MinerU；20～39 或检测到表格候选时使用 PaddleOCR Structure；其余使用 PaddleOCR Text。
- 扫描页：30 分及以上使用 MinerU；20～29 使用 PaddleOCR Structure；0～19 使用 PaddleOCR Text。单个模糊的分数线索不计入复杂度；至少 3 个视觉分数候选才加 30 分。

1.3.0 的阈值调整依据是 OCR_Test_Set_V1 的本地预检分数和生成的路由夹具，不是人工识别准确率验证。不得只凭分数覆盖强制升级信号。

V1.2（路由规则 1.4.0）不改变上述初始路由判定，在其上增加：

- 可执行计划 `RoutePlan`（primary / fallbacks / max_attempts / retry_policy / escalation_conditions / budget_policy / reason / rules_version），每页最多 2 次 Provider 调用、最多 1 次升级，不允许循环；
- 质量门禁：Provider 返回成功不等于页面成功，由 `quality/` 七维度评估后决定 accept / escalate / partial / review；
- 三类失败分开记录：`transport_or_service`（同 Provider 重试）、`invalid_result`（切换到下一引擎）、`quality_below_bar`（按维度与预算升级）；
- 原生文字保护：原生文字通过的页面仅因 warning 不升级到 OCR，hard failure 升级后保留原生文本。

完整说明见 `docs/v1.2/04_SMART_ROUTING_AND_ESCALATION.md`。

## 5. 第三关：路由决策表

  条件                         首选                  备用/升级
  ---------------------------- --------------------- ----------------------------
  原生文字与基础结构通过       PyMuPDF               pdfplumber
  原生文字通过、复杂结构失败   原生文字保留          MinerU VLM
  普通扫描文字                 PaddleOCR text OCR    MinerU VLM
  简单表格/表单扫描件          PaddleOCR structure   MinerU VLM
  复杂表格                     MinerU VLM            PaddleOCR 针对文字区域补充
  多栏/复杂阅读顺序            MinerU VLM            PaddleOCR 文字补充
  公式密集                     MinerU VLM            进入复核队列
  图文混排                     MinerU VLM            对问题区域进行补充识别
  普通独立图片                 PaddleOCR text OCR    MinerU VLM
  含复杂表格的独立图片         PaddleOCR structure   MinerU VLM
  复杂图文独立图片             MinerU VLM            人工复核

## 6. 页面级与区域级策略

V1.0 默认页面级路由。

区域级补充仅在以下情况启用： - 同一页面中存在原生文字和局部扫描区域。 -
某个表格区域失败，但页面正文已成功。 - OCR 输出显示局部区域文字缺失。 -
Provider 返回可映射到原页面的区域坐标。

区域处理必须记录： - 原始页面编号。 - 区域 bbox。 - 裁剪图哈希。 -
坐标变换。 - 使用的 Provider 和模型。 - 与页面整体结果的合并规则。

如果 Provider
不支持区域级输入或坐标映射不可靠，则退回页面级处理，不得伪造区域坐标。

## 7. 质量检查与升级

### 7.1 质量检查项

-   所有输入页面均有处理状态。
-   输出正文非预期空白。
-   乱码和替换字符比例。
-   重复文本比例。
-   坐标是否超出页面。
-   阅读顺序异常。
-   表格行列数异常。
-   数字、日期、金额的可疑格式。
-   Provider 是否返回部分结果。
-   公式是否缺失或被普通文本替代。

### 7.2 升级策略

  ------------------------------------------------------------------------------------
  首次处理                            质量失败后的动作
  ----------------------------------- ------------------------------------------------
  PyMuPDF 原生文字                    先检查解码与布局；结构失败时 MinerU

  PyMuPDF 表格                        pdfplumber；仍失败时 MinerU

  PaddleOCR text                      MinerU VLM

  PaddleOCR structure                 MinerU VLM

  MinerU VLM                          PaddleOCR
                                      对可分离文字区域补充；复杂结构仍失败则人工复核
  ------------------------------------------------------------------------------------

每页自动升级最多一次。Provider
的瞬时网络错误重试与"换模型升级"分开计数。

## 8. 路由伪代码

``` python
def route_page(page, features, policy):
    if features.native_text_passes:
        native = parse_native(page)

        if native.text_quality_passes and native.structure_quality_passes:
            return native

        if native.text_quality_passes:
            return merge_native_text_with_mineru_structure(
                native,
                parse_mineru(page)
            )

        # Native extraction is unreliable; continue to visual route.

    if features.has_complex_layout:
        return parse_mineru(page)

    if features.has_simple_table_or_form:
        return parse_paddle_structure(page)

    return parse_paddle_text(page)
```

生产实现必须增加异常处理、超时、缓存、成本预算、Provider
能力检查和质量升级状态。

## 9. 路由日志要求

每个页面记录： - 预检特征。 - 规则版本。 - 候选 Provider。 - 最终
Provider。 - 选择理由。 - 被排除 Provider 及原因（可选）。 -
升级次数。 - 处理耗时。 - API 用量和费用（若可获取）。 - 质量检查结果。

## 10. 路由验收

-   同一输入和规则版本可复现相同初始路由。
-   每个页面都有明确路由结果或失败原因。
-   原生文字质量通过的页面不无故调用 OCR。
-   普通扫描页不无故进入 MinerU。
-   复杂页面不会仅因 OCR 文字 confidence 较高而跳过结构检查。
-   失败升级只作用于问题页面。
-   每个路由结果均可解释和审计。
