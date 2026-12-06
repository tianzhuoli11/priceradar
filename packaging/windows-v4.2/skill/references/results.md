# 结果解释

## 筛选规则

每个 SKU 用本次表格中自己的红线：`红线 − 20 ≤ 搜索卡片价格 < 红线`，下界最低为 0。例如红线 ¥100 时，显示 ¥80.00 至 ¥99.99。等于红线不算低价。

只有标题中含独立、完整的目标型号（如 B913A1S，不含 B913A1S2、B913A1C 等），且包装规格不是其他规格的商品，才算区间候选。型号或规格有歧义的（多个型号、型号后粘连数字、无型号但品牌品类一致、包装数量矛盾等）列为「待人工确认」，单独保存，不计入破价候选；型号不符或明显是其他商品的不展示。每条都写有匹配理由。

卡片上同时有主价和灰价时，按两者中较低的比较。低于区间的候选不展示，但保存在报告旁的 `evidence_all_candidates.json`，用户问起时可以离线查看。

## 回复用户时给出

| 内容 | 字段 |
| --- | --- |
| 表格名 | `excel_name` |
| 任务状态 | `summary.task_state` |
| 已完成 / 本批 SKU | `summary.sku_complete` / `summary.sku_total` |
| 已采商品 | `summary.products_total` |
| 区间候选（SKU 精确匹配） | `summary.candidates_band`，各 SKU 见 `summary.per_sku` |
| 区间内待人工确认 | `summary.review_required_band`（各 SKU 的 `per_sku[].review`），清单在 `report_review_csv` 和 Excel「待人工确认」工作表 |
| 未完整覆盖 | `summary.not_fully_covered` |
| 待后续批次 | `remaining_skus` |
| 暂停原因 | `pause_reason` |
| 网页 / Excel / CSV | `report_html` / `report_xlsx` / `report_csv` |

每次都附上这句话：

> 本报告为京东搜索卡片价格初筛结果，仅显示低于红线 20 元以内的候选。商品实际品牌、型号、购买规格、箱规、优惠条件及到手价需人工核验。

## 网页看板（v4.2）

`report_html` 是「PriceRadar · 京东价格监控看板」，深色界面，本地网页文件，双击即可用 Chrome 或 Edge 打开，不需要联网服务器：

- 顶部三个数字：本次查询 SKU（`summary.sku_total`）、查询商品链接（`summary.products_total`，各 SKU 去重后的有效商品链接数）、破价候选（`summary.candidates_band`）。
- 下方每个 SKU 默认折叠，显示红线和破价候选数；点开后是商品标题、红线价、搜索卡片价、低于红线的差额、店铺和「查看商品」链接。
- 未查完的 SKU 带「部分采集 / 已暂停 / 未查询」标识；暂停原因等细节在底部「查看批次详情」中。
- 「导出 Excel」指向同一文件夹里的 `batch_report.xlsx`。
- 因 BrowserSkill 未取得浏览器控制权而暂停时，结果里的 `pause_reason` 会说明这不是京东限制；`pause_detail` 是原始停止原因（如 `BSK_COOPERATION_SYNC_FAILED`），照原文转述，不要自行重试。

## 优先级（只用于排序，不是结论）

- A：型号匹配，标题疑似整箱
- A2：型号匹配，包装线索不明（规格待核验）

## 措辞

- 用「疑似低价候选，待人工核验」，不用「已破价」。
- 候选为 0 且已完整覆盖：「已采范围内没有落在区间内的候选」，不说「没有破价」。
- 未完整覆盖或未采集：必须逐个点名。
