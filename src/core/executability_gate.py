# -*- coding: utf-8 -*-
"""交易日可执行性闸门（纯函数模块）。

给定某个交易日的日线 OHLCV 与昨收，判断该标的当天是否可实际买入/卖出：

- 成交量为 0：停牌，买卖均不可执行。
- 全天只有一个价格且封在涨停价：买不到（卖单仍可成交）。
- 全天只有一个价格且封在跌停价：卖不出（买单仍可成交）。
- 其余可验证情况：可买可卖。
- 缺少昨收、缺少最高/最低价、成交量缺失或非法时无法验证，返回 ``unknown``，
  不默认视为可交易。

涨跌停幅度按板块区分：主板 10%、创业板/科创板 20%、北交所 30%、ST 5%。
价格统一按“分”做整数运算，避免浮点舍入误差。本模块不参与现有分析、回测和
统计口径，默认不被主流程调用；预留接入位置见
``docs/executability-and-data-quality.md``。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from enum import Enum
from typing import Any, Optional

from data_provider.base import (
    is_bse_code,
    is_kc_cy_stock,
    is_st_stock,
    normalize_stock_code,
)

PRICE_LIMIT_PCT_MAIN = Decimal("0.10")
PRICE_LIMIT_PCT_GROWTH = Decimal("0.20")
PRICE_LIMIT_PCT_BSE = Decimal("0.30")
PRICE_LIMIT_PCT_ST = Decimal("0.05")

REASON_TRADABLE = "tradable"
REASON_SUSPENDED = "suspended_zero_volume"
REASON_LIMIT_UP_SEALED = "limit_up_sealed"
REASON_LIMIT_DOWN_SEALED = "limit_down_sealed"
REASON_UNKNOWN_STOCK_CODE = "stock_code_missing"
REASON_UNKNOWN_VOLUME = "volume_missing"
REASON_UNKNOWN_INVALID_VOLUME = "volume_invalid"
REASON_UNKNOWN_INTRADAY_RANGE = "intraday_range_missing"
REASON_UNKNOWN_PRICE = "price_invalid"
REASON_UNKNOWN_PRE_CLOSE = "pre_close_missing"
REASON_UNKNOWN_INVALID_PRE_CLOSE = "pre_close_invalid"

_CENT = Decimal("1")
_HUNDRED = Decimal("100")
_NUMERIC_ERRORS = (InvalidOperation, TypeError, ValueError)


class ExecutabilityStatus(str, Enum):
    """当日可执行性结论。"""

    TRADABLE = "tradable"
    SUSPENDED = "suspended"
    BUY_BLOCKED = "buy_blocked"
    SELL_BLOCKED = "sell_blocked"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ExecutabilityResult:
    """单只股票单个交易日的可执行性判定结果。

    ``can_buy`` / ``can_sell`` 为 ``None`` 表示无法验证，而不是可交易。
    """

    stock_code: str
    trade_date: Optional[date]
    status: ExecutabilityStatus
    can_buy: Optional[bool]
    can_sell: Optional[bool]
    reason: str
    limit_pct: Optional[Decimal] = None
    limit_up_price: Optional[Decimal] = None
    limit_down_price: Optional[Decimal] = None

    @property
    def tradable(self) -> bool:
        """仅在已确认可买可卖时为 True。"""

        return self.status is ExecutabilityStatus.TRADABLE

    @property
    def verified(self) -> bool:
        """是否得出了可验证的买卖结论。"""

        return self.can_buy is not None


def resolve_price_limit_pct(
    stock_code: str,
    stock_name: Optional[str] = None,
) -> Decimal:
    """返回该股票适用的涨跌停比例（0.10 表示 10%）。

    ST 风险警示股按需求约定统一为 5%，优先于板块判断；如需按交易所真实规则
    对创业板/科创板/北交所 ST 保留板块比例，调用方可显式传入
    ``price_limit_pct`` 覆盖。
    """

    if stock_name and is_st_stock(stock_name.strip()):
        return PRICE_LIMIT_PCT_ST

    code = normalize_stock_code((stock_code or "").strip())
    if is_bse_code(code):
        return PRICE_LIMIT_PCT_BSE
    if is_kc_cy_stock(code):
        return PRICE_LIMIT_PCT_GROWTH
    return PRICE_LIMIT_PCT_MAIN


def compute_limit_prices(
    pre_close: Any,
    limit_pct: Any,
) -> tuple[Decimal, Decimal]:
    """按“分”整数运算计算涨停价与跌停价。

    ``limit_pct`` 接受 0.10 形式的小数或 10 形式的百分数；``"10%"`` 亦可。
    价格四舍五入到 0.01 元，返回 ``(limit_up_price, limit_down_price)``。
    """

    pre_close_cents = _price_to_cents(pre_close)
    if pre_close_cents <= 0:
        raise ValueError("pre_close must be positive")

    pct = _as_ratio(limit_pct)
    if pct < 0:
        raise ValueError("limit_pct must be non-negative")

    prices = tuple(
        _cents_to_price(
            int(
                (Decimal(pre_close_cents) * factor).quantize(
                    _CENT, rounding=ROUND_HALF_UP
                )
            )
        )
        for factor in (Decimal("1") + pct, Decimal("1") - pct)
    )
    return prices[0], prices[1]


def evaluate_bar_executability(
    *,
    stock_code: str,
    stock_name: Optional[str] = None,
    trade_date: Optional[date] = None,
    open_price: Any = None,
    high_price: Any = None,
    low_price: Any = None,
    close_price: Any = None,
    volume: Any = None,
    pre_close: Any = None,
    price_limit_pct: Any = None,
) -> ExecutabilityResult:
    """判断单个交易日的可执行性。

    该函数只读取传入的日线值，不访问数据库、数据源或全局配置。无法验证的情况
    返回 ``ExecutabilityStatus.UNKNOWN`` 且 ``can_buy``/``can_sell`` 为 ``None``。
    """

    code = normalize_stock_code((stock_code or "").strip())
    if not code:
        return ExecutabilityResult(
            "", trade_date, ExecutabilityStatus.UNKNOWN, None, None,
            REASON_UNKNOWN_STOCK_CODE,
        )

    limit_pct = (
        _as_ratio(price_limit_pct)
        if price_limit_pct is not None
        else resolve_price_limit_pct(code, stock_name)
    )

    limit_up_price = limit_down_price = None
    pre_close_cents = None
    if pre_close is not None:
        try:
            pre_close_cents = _price_to_cents(pre_close)
        except _NUMERIC_ERRORS:
            pre_close_cents = None
        if pre_close_cents is not None and pre_close_cents > 0:
            limit_up_price, limit_down_price = compute_limit_prices(
                pre_close, limit_pct
            )
        else:
            pre_close_cents = None

    def result(
        status: ExecutabilityStatus,
        can_buy: Optional[bool],
        can_sell: Optional[bool],
        reason: str,
    ) -> ExecutabilityResult:
        return ExecutabilityResult(
            code, trade_date, status, can_buy, can_sell, reason,
            limit_pct, limit_up_price, limit_down_price,
        )

    def unknown(reason: str) -> ExecutabilityResult:
        return result(ExecutabilityStatus.UNKNOWN, None, None, reason)

    volume_value = _as_optional_decimal(volume)
    if volume is None:
        return unknown(REASON_UNKNOWN_VOLUME)
    if volume_value is None or volume_value < 0:
        return unknown(REASON_UNKNOWN_INVALID_VOLUME)
    if volume_value == 0:
        return result(ExecutabilityStatus.SUSPENDED, False, False, REASON_SUSPENDED)

    if high_price is None or low_price is None:
        return unknown(REASON_UNKNOWN_INTRADAY_RANGE)
    try:
        high_cents = _price_to_cents(high_price)
        low_cents = _price_to_cents(low_price)
    except _NUMERIC_ERRORS:
        return unknown(REASON_UNKNOWN_PRICE)
    if high_cents <= 0 or low_cents <= 0:
        return unknown(REASON_UNKNOWN_PRICE)

    # 日内出现多个价格，说明当天有连续竞价成交，涨停/跌停未封死。
    if high_cents != low_cents:
        return result(ExecutabilityStatus.TRADABLE, True, True, REASON_TRADABLE)

    if limit_up_price is None or limit_down_price is None:
        return unknown(
            REASON_UNKNOWN_PRE_CLOSE
            if pre_close is None
            else REASON_UNKNOWN_INVALID_PRE_CLOSE
        )
    if high_cents == _price_to_cents(limit_up_price):
        return result(
            ExecutabilityStatus.BUY_BLOCKED, False, True, REASON_LIMIT_UP_SEALED
        )
    if high_cents == _price_to_cents(limit_down_price):
        return result(
            ExecutabilityStatus.SELL_BLOCKED, True, False, REASON_LIMIT_DOWN_SEALED
        )
    return result(ExecutabilityStatus.TRADABLE, True, True, REASON_TRADABLE)


def _as_decimal(value: Any) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("boolean is not a price or volume")
    if isinstance(value, Decimal):
        decimal = value
    else:
        text = str(value).strip().replace(",", "")
        if not text:
            raise ValueError("empty numeric value")
        decimal = Decimal(text)
    if not decimal.is_finite():
        raise ValueError("non-finite numeric value")
    return decimal


def _as_optional_decimal(value: Any) -> Optional[Decimal]:
    try:
        return _as_decimal(value)
    except _NUMERIC_ERRORS:
        return None


def _as_ratio(value: Any) -> Decimal:
    """把比例/百分数统一为小数比例。"""

    if isinstance(value, str):
        text = value.strip()
        ratio = (
            Decimal(text[:-1].strip()) / _HUNDRED
            if text.endswith("%")
            else Decimal(text)
        )
    else:
        ratio = _as_decimal(value)
    return ratio / _HUNDRED if ratio > 1 else ratio


def _price_to_cents(value: Any) -> int:
    return int(
        (_as_decimal(value) * _HUNDRED).quantize(_CENT, rounding=ROUND_HALF_UP)
    )


def _cents_to_price(cents: int) -> Decimal:
    return (Decimal(cents) / _HUNDRED).quantize(Decimal("0.01"))


__all__ = [
    "ExecutabilityResult",
    "ExecutabilityStatus",
    "PRICE_LIMIT_PCT_BSE",
    "PRICE_LIMIT_PCT_GROWTH",
    "PRICE_LIMIT_PCT_MAIN",
    "PRICE_LIMIT_PCT_ST",
    "REASON_LIMIT_DOWN_SEALED",
    "REASON_LIMIT_UP_SEALED",
    "REASON_SUSPENDED",
    "REASON_TRADABLE",
    "compute_limit_prices",
    "evaluate_bar_executability",
    "resolve_price_limit_pct",
]
