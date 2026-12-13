# 前次分析复盘卡片（大盘 / 个股）设计

## 1. 目标与范围

在个股报告页与大盘复盘页各新增一张「前次分析复盘」卡片，评估**上一次分析**的可信度与达成率，并展示该标的最近 10 次方向命中率。

已确认口径：

- 只评「前一次」，展示最近 10 次方向命中率。
- 达成率 = 方向 + 价位综合（百分制）。
- 可信度 = 规则打分 0-100，档位 high（≥75）/ medium（50-74）/ low（<50），附扣分原因。
- 生成报告时计算，**零 DB 迁移**，写入报告 `context_snapshot`。
- 验证窗口：被评估报告日之后最多 5 个交易日（实际有几根用几根）。
- 上一份报告缺失或前向行情缺失时静默跳过；前端卡片降级为「暂无可评估数据」，不报错。

不做：新数据库表、新 API 端点、LLM 参与打分、跨标的横向排名。

## 2. 数据落点（零迁移）

沿用 `AnalysisHistory.context_snapshot`（JSON 文本列）追加两个键：

```json
{
  "prev_evaluation": { "...": "见第 4 节契约" },
  "recent_evaluations": [ { "...": "见第 4 节契约" } ]
}
```

- 写入：个股分析的两处 `db.save_analysis_history(...)` 之前；大盘复盘 `_persist_market_review_history` 落库之前。
- 读取：历史详情接口原样透传 `context_snapshot`，前端 `toCamelCase` 深度转换后得到 `prevEvaluation` / `recentEvaluations`。
- 因此**不改** `api/v1/schemas/history.py`、`api/v1/endpoints/history.py`、`src/services/history_service.py`。

## 3. 后端设计

### 3.1 新增 `src/services/prev_analysis_evaluator.py`

模块级常量：

- `EVAL_WINDOW_TRADE_DAYS = 5`
- `EVAL_LOOKBACK_DAYS = 30`
- `RECENT_EVALUATION_LIMIT = 10`
- `NEUTRAL_BAND_PCT = 2.0`

对外唯一入口：

```python
def build_prev_analysis_evaluation(
    *,
    db,
    code: str,
    report_type: str,
    current_query_id: str,
    current_payload: Optional[Dict[str, Any]] = None,
    stock_repo: Optional[StockRepository] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """返回 {"prev_evaluation": {...}, "recent_evaluations": [...]}；任何异常返回 {}。"""
```

流程：

1. `db.get_analysis_history(code=code, days=30, limit=20)`，过滤 `report_type` 相同、`query_id != current_query_id`，取 `created_at` 最大的一条作为「前次报告」；没有则返回 `{}`。
2. 解析 `record.raw_result` 与 `record.context_snapshot`（`src.utils.data_processing.parse_json_field`）。
3. `report_type == "market_review"` → 第 3.3 节大盘口径；否则 → 第 3.2 节个股口径。
4. 评估结果为 `None` → 返回 `{}`。
5. 滚动累积：`recent_evaluations = [本次条目] + 前次 context_snapshot.recent_evaluations`，按 `report_id` 去重，截断到 10 条（新→旧）。
6. 整体 `try/except Exception`，异常 `logger.warning` 后返回 `{}`（fail-open）。

### 3.2 个股口径

输入：前次 `raw_result`（完整报告 JSON）+ 日线。

- 方向预期：`action` ∈ {`buy`,`add`} → `up`；{`reduce`,`sell`,`avoid`} → `down`；`hold` → `not_down`；其余 → `not_up`。`action` 缺失时回落 `core_conclusion.signal_type` 文案关键词（买/加仓 vs 卖/减仓/回避）。
- 价位：`battle_plan.sniper_points.ideal_buy / take_profit / stop_loss`（兼容顶层同名键），经 `float()` 安全解析，非正数视为缺失。
- 前向 K 线：`StockRepository.get_forward_bars(code=record.code, analysis_date=report_date, eval_window_days=5)`；报告日收盘价用 `get_start_daily(code, analysis_date=report_date).close`。
- 若 DB 无前向 K 线且调用方未提供 bar 兜底 → 返回 `None`（不产生评估）。
- 命中判定（`start_close` 为报告日收盘）：
  - `up`: `last_close > start_close`
  - `down`: `last_close < start_close`
  - `not_down`: `last_close >= start_close * (1 - 2%)`
  - `not_up`: `last_close <= start_close * (1 + 2%)`
  - `neutral`: `|last_close/start_close - 1| <= 2%`
- 价位判定：`ideal_buy_hit = max(high) >= ideal_buy`；`take_profit_hit = max(high) >= take_profit`；`stop_loss_breached = min(low) <= stop_loss`。
- 目标达成率：`expected_pct = (take_profit - ideal_buy) / ideal_buy * 100`；`actual_pct = (max(high) - start_close) / start_close * 100`；`progress = clamp(actual_pct / expected_pct, 0, 1)`。

打分（满分 100）：

| 维度 | 权重 | 规则 |
| --- | --- | --- |
| 方向 | 40 | 命中 40；未命中 0 |
| 价位 | 35 | ideal_buy 触及 +10；take_profit 触及 +15；stop_loss 击穿 −10；clamp [0,35] |
| 目标 | 25 | `progress * 25`；`expected_pct <= 0` 时该维度不可用 |

- `ideal_buy` 与 `take_profit` 同时缺失 → `basis="direction_only"`，方向分按 100 归一（命中 100 / 未命中 0），价位与目标字段输出 `null`。
- `score = clamp(round(总分), 0, 100)`；`level`：≥75 `high`，≥50 `medium`，否则 `low`。
- `penalties`：`方向未命中` / `未触及理想买点` / `未达目标价` / `击穿止损位`。
- `direction.detail` 为单条 `{name: record.name, expected, change_pct, hit}`。

### 3.3 大盘口径

前次 payload 无逐指数点位预测，方向立场取结构化 `market_light.status`：`green → up`，`red → down`，`yellow → neutral`；`market_light` 缺失 → 返回 `None`。

- 评估指数：前次 payload `indices` 中去掉 VIX，优先匹配上证指数 / 深证成指 / 创业板指（按 `name` 或 `code`），最多 3 个。
- 起点：前次 payload 中该指数 `current`。终点优先级：
  1. `StockRepository.get_forward_bars(code=index_code, ...)` 的最后收盘；
  2. 本次 `current_payload.indices` 中同 `code` 的 `current`（连续每日运行时的常见路径，零额外请求）；
  3. 都没有 → 该指数剔除。
- `change_pct = (end / start - 1) * 100`；命中规则同 3.2（`up/down/neutral`）。
- 打分：无点位目标 → `basis="direction_only"`，`score = 命中指数数 / 有效指数数 * 100`；`price` 与 `target` 全部 `null`，`penalties` 仅保留 `方向未命中`。
- 全部指数均无终点数据 → 返回 `None`。
- 大盘路径**不实例化** `DataFetcherManager`，不新增网络请求。

### 3.4 生成链路接入

- `src/core/pipeline.py`
  - 标准路径：L1036-L1058 保存前，`context_snapshot.update(build_prev_analysis_evaluation(...))`。
  - Agent 路径：L2006-L2030 保存前，同样注入。
  - 两处都在 `try` 内，评估异常不得影响主流程。
- `src/core/market_review.py`
  - `_persist_market_review_history` 构造 `context_snapshot` 后、`save_analysis_history` 前注入，`current_payload=market_review_payload`。

## 4. 载荷契约

```json
{
  "prev_evaluation": {
    "scope": "stock",
    "report_id": 41,
    "report_date": "2026-11-24",
    "evaluated_at": "2026-11-29T10:00:00",
    "score": 72,
    "level": "medium",
    "basis": "full",
    "direction": {
      "expected": "up",
      "hit": true,
      "detail": [{"name": "上证指数", "expected": "up", "change_pct": 1.21, "hit": true}]
    },
    "price": {
      "ideal_buy": 12.3,
      "ideal_buy_hit": true,
      "take_profit": 15.0,
      "take_profit_hit": false,
      "stop_loss": 11.5,
      "stop_loss_breached": false
    },
    "target": {"expected_pct": 21.95, "actual_pct": 8.13, "progress": 0.37},
    "window": {"start": "2026-11-25", "end": "2026-11-28", "trade_days": 4},
    "penalties": ["未达目标价"]
  },
  "recent_evaluations": [
    {
      "report_id": 41,
      "report_date": "2026-11-24",
      "score": 72,
      "direction_hit": true,
      "evaluated_at": "2026-11-29T10:00:00"
    }
  ]
}
```

字段可为 `null` 的场景：无价位计划（`price.*`、`target.*`）、无前向行情（不产生评估）。`basis="direction_only"` 表示仅方向口径，前端展示口径徽标。

## 5. 前端设计

- `apps/dsa-web/src/types/analysis.ts`
  - 新增 `PriorAnalysisEvaluation`、`PriorEvaluationDirection(Item)`、`PriorEvaluationPrice`、`PriorEvaluationTarget`、`PriorEvaluationWindow`、`RecentEvaluation`。
  - `ReportDetails.contextSnapshot` 类型追加 `prevEvaluation?`、`recentEvaluations?`。
- 新增 `apps/dsa-web/src/components/report/PriorAnalysisEvaluationCard.tsx`
  - props：`evaluation?`、`recentEvaluations?`、`language?`、`className?`。
  - 复用 `SectorFundFlowCard` 的 Card 结构、`home-panel-card` / `label-uppercase` / `bg-primary/10` 视觉语言。
  - 顶部：标题 + 可信度档位 chip（high=success / medium=warning / low=danger）+ `direction_only` 口径徽标。
  - 主体：大号 `score` + 分段进度条；「方向命中 / 价位达成 / 目标达成率 / 评估窗口」四项；`penalties` 以 warning 文本列出。
  - 底部：最近 10 次方向命中率（`hits/total`）+ 迷你分数条列表。
  - `evaluation` 为空 → 仍渲染卡片，正文「暂无可评估数据」。
  - 中 / 英 / 韩三语言内置；`data-testid="prior-analysis-evaluation-card"`。
- `apps/dsa-web/src/components/report/ReportSummary.tsx`
  - `ReportStrategy` 之后挂载，取 `details?.contextSnapshot?.prevEvaluation` 与 `details?.contextSnapshot?.recentEvaluations`。
- `apps/dsa-web/src/components/report/MarketReviewReportView.tsx`
  - `SectorFundFlowCard` 之后挂载，取 `report?.details?.contextSnapshot` 同名键。
- `apps/dsa-web/src/components/report/index.ts` 导出新组件。

## 6. 验证

- `.\.venv\Scripts\python.exe -m py_compile src/services/prev_analysis_evaluator.py src/core/pipeline.py src/core/market_review.py`
- `.\.venv\Scripts\python.exe -m pytest tests/test_prev_analysis_evaluator.py -q`
- `cd apps/dsa-web && npm run lint && npm run build`
- `cd apps/dsa-web && npx vitest run src/components/report/__tests__/PriorAnalysisEvaluationCard.test.tsx`
- 回归：`npx vitest run src/components/report/__tests__/MarketReviewReportView.test.tsx src/components/report/__tests__/ReportDetails.test.tsx`

单测覆盖：方向命中 / 未命中、ideal_buy 触及、take_profit 触及、stop_loss 击穿、方向型 `not_down`/`not_up`、前向行情缺失返回 `{}`、`recent_evaluations` 截断 10 条、大盘无点位目标时 `basis=direction_only`、大盘 `market_light` 缺失返回 `{}`；前端渲染数值、空态文案、最近 10 次命中率。

## 7. 风险与回滚

- 风险：报告保存链路新增一次历史查询 + 一次 DB 日线读取（大盘最多 3 个指数查询），均 fail-open；不改变既有字段与 API schema。
- 风险：大盘立场依赖 `market_light.status`，无该字段的历史报告不产生评估（符合“暂无可评估数据”）。
- 回滚：删除两处 `context_snapshot.update(...)` 注入即恢复原行为；已写入的历史 JSON 键对旧前端无副作用。
