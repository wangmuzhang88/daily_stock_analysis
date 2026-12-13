# 可执行性闸门与行情数据质量检查

本文说明两个默认不改变现有分析、回测和统计口径的独立能力：

- 交易日可执行性闸门：判断某只股票在某个交易日能否实际买入/卖出。
- 行情数据质量四态检查：对取回的日线数据给出 `PASS` / `WARN` / `FAIL` / `SKIP` 判定。

两者都是纯函数模块，只读取传入参数，不访问数据库、数据源或全局配置。

## 1. 交易日可执行性闸门

模块：`src/core/executability_gate.py`

### 公开函数

```python
resolve_price_limit_pct(stock_code: str, stock_name: str | None = None) -> Decimal
compute_limit_prices(pre_close: Any, limit_pct: Any) -> tuple[Decimal, Decimal]
evaluate_bar_executability(
    *,
    stock_code: str,
    stock_name: str | None = None,
    trade_date: date | None = None,
    open_price: Any = None,
    high_price: Any = None,
    low_price: Any = None,
    close_price: Any = None,
    volume: Any = None,
    pre_close: Any = None,
    price_limit_pct: Any = None,
) -> ExecutabilityResult
```

`ExecutabilityResult` 字段：`stock_code`、`trade_date`、`status`、`can_buy`、`can_sell`、
`reason`、`limit_pct`、`limit_up_price`、`limit_down_price`。

`can_buy` / `can_sell` 为 `None` 表示无法验证，不表示可交易。

### 判定规则

| 条件 | status | can_buy | can_sell |
| --- | --- | --- | --- |
| 成交量为 0 | `suspended` | `False` | `False` |
| 全天只有一个价格且等于涨停价 | `buy_blocked` | `False` | `True` |
| 全天只有一个价格且等于跌停价 | `sell_blocked` | `True` | `False` |
| 日内出现多个价格，或单日平价但未触及涨跌停 | `tradable` | `True` | `True` |
| 缺股票代码、成交量、最高/最低价、昨收，或数值非法 | `unknown` | `None` | `None` |

“全天只有一个价格”以最高价等于最低价为准；缺少最高价或最低价时返回 `unknown`，
不会仅凭收盘价推断封板。

### 板块与 ST 规则

| 标的 | 涨跌停比例 |
| --- | --- |
| 主板 | 10% |
| 创业板（`300` / `301`）、科创板（`688`） | 20% |
| 北交所（`92` / `43` / `83` / `87` / `88` 等现有识别口径） | 30% |
| ST / *ST | 5% |

ST 按需求约定优先于板块判断；如调用方需要按交易所真实规则对不同板块的 ST 保留
板块比例，可显式传入 `price_limit_pct` 覆盖。

### 价格精度

涨跌停价先换算为整数“分”，按 `ROUND_HALF_UP` 四舍五入，再转回两位小数
`Decimal`。例如昨收 `10.05`、10% 涨停价为 `11.06`，不会出现 `11.055000000001`
之类的浮点误差。`limit_pct` 接受 `0.10`、`10` 或 `"10%"` 三种写法。

## 2. 行情数据质量四态检查

模块：`src/services/market_data_quality.py`

### 公开函数

```python
check_market_data_quality(
    bars: Any,
    *,
    context: DataQualityContext | None = None,
    checks: Sequence[DataQualityCheck] | None = None,
) -> DataQualityReport
```

`bars` 支持 `pandas.DataFrame`、单条 `Mapping` 或 `Mapping` 序列；列名兼容
`date` / `trade_date` / `日期`、`close` / `收盘` 等常见别名。

`DataQualityContext`：`stock_code`、`start_date`、`end_date`、`min_rows`、
`required_fields`、`expected_trading_dates`。其中 `expected_trading_dates` 由调用方
注入目标市场交易日历。

`DataQualityReport`：`status`、`issues`、`checked_rows`、`reasons`、`passed`、
`to_dict()`。

### 检查项

| 检查项 | 触发条件 | 状态 |
| --- | --- | --- |
| `empty_data` | 行情为空 | `FAIL` |
| `insufficient_rows` | 行数少于 `min_rows` | `WARN` |
| `missing_field:*` / `empty_field:*` | 关键字段缺失或整列为空 | `FAIL` |
| `partial_field:*` | 部分行关键字段为空 | `WARN` |
| `negative_price` | 价格为负 | `FAIL` |
| `zero_price` | 价格全部为 0 | `FAIL` |
| `zero_price_partial` | 存在 0 价格 | `WARN` |
| `negative_volume` | 成交量为负 | `FAIL` |
| `zero_volume` | 成交量全部为 0 | `FAIL` |
| `date_unparsable` | 日期字段无法解析 | `FAIL` |
| `date_out_of_requested_range` | 返回日期超出请求区间 | `FAIL` |
| `single_day_for_range` | 请求多日区间却只返回单日 | `FAIL` |
| `range_truncated` | 返回数据未覆盖完整请求区间 | `WARN` |
| `duplicate_dates` | 存在重复日期 | `WARN` |
| `non_trading_dates` | 存在交易日历之外的日期 | `WARN` |
| `missing_trading_dates` | 交易日历内缺少交易日 | `WARN` |
| `calendar_missing` | 跨日请求未提供交易日历 | `SKIP` |
| `calendar_empty` | 交易日历覆盖区间为空 | `SKIP` |
| `calendar_coverage_exceeded` | 数据日期超出交易日历覆盖区间 | `SKIP` |
| `request_range_incomplete` / `request_range_reversed` | 请求区间本身不完整或颠倒 | `SKIP` |

聚合优先级为 `FAIL` > `WARN` > `SKIP` > `PASS`。只要存在无法验证的检查项且没有
更严重的结论，整体返回 `SKIP`，不会默认 `PASS`。

### 扩展方式

默认检查列表为 `DEFAULT_CHECKS`。新增检查只需实现：

```python
def my_check(
    bars: tuple[Mapping[str, Any], ...],
    context: DataQualityContext,
) -> Iterable[DataQualityIssue]:
    ...
```

然后传入 `checks=DEFAULT_CHECKS + (my_check,)`，或传入完全自定义的列表。单项检查
抛出异常时只记录一条 `check_exception:<name>` 的 `SKIP`，不影响其它检查执行。

## 3. 接入状态

- 数据质量检查：仅在
  `StockAnalysisPipeline.fetch_and_save_stock_data()` 取数成功后调用一次，只记录
  `WARN` / `FAIL` 日志；不改变 fallback、重试、保存或分析结果。
- 可执行性闸门：默认不接入任何流程，尤其不接入回测样本过滤，避免改变既有收益、
  胜率或统计口径。预留接入位置：
  - 回测/后验评估：在确定入场或离场日时调用 `evaluate_bar_executability`，由调用方
    决定是否过滤或标注；
  - 选股、告警或持仓风险：作为只读标注字段，不改变原有排序和评分。

## 4. 验证

```bash
python -m pytest tests/test_executability_gate.py tests/test_market_data_quality.py
python -m py_compile src/core/executability_gate.py src/services/market_data_quality.py
flake8 src/core/executability_gate.py src/services/market_data_quality.py
```
