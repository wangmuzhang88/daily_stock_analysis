# -*- coding: utf-8 -*-
"""Tests for the daily-bar executability gate."""

from datetime import date
from decimal import Decimal

import pytest

from src.core.executability_gate import (
    PRICE_LIMIT_PCT_BSE,
    PRICE_LIMIT_PCT_GROWTH,
    PRICE_LIMIT_PCT_MAIN,
    PRICE_LIMIT_PCT_ST,
    REASON_LIMIT_DOWN_SEALED,
    REASON_LIMIT_UP_SEALED,
    REASON_SUSPENDED,
    REASON_TRADABLE,
    REASON_UNKNOWN_INVALID_PRE_CLOSE,
    REASON_UNKNOWN_INTRADAY_RANGE,
    REASON_UNKNOWN_PRE_CLOSE,
    REASON_UNKNOWN_VOLUME,
    ExecutabilityStatus,
    compute_limit_prices,
    evaluate_bar_executability,
    resolve_price_limit_pct,
)

TRADE_DATE = date(2026, 1, 5)


@pytest.mark.parametrize(
    ("code", "name", "expected"),
    [
        ("600519", "贵州茅台", PRICE_LIMIT_PCT_MAIN),
        ("000001", "平安银行", PRICE_LIMIT_PCT_MAIN),
        ("300750", "宁德时代", PRICE_LIMIT_PCT_GROWTH),
        ("688981", "中芯国际", PRICE_LIMIT_PCT_GROWTH),
        ("920748", "北交所样本", PRICE_LIMIT_PCT_BSE),
        ("830799", "北交所样本", PRICE_LIMIT_PCT_BSE),
        ("600519", "ST德豪", PRICE_LIMIT_PCT_ST),
        ("000001", "*ST美丽", PRICE_LIMIT_PCT_ST),
    ],
)
def test_resolve_price_limit_pct_by_board(code, name, expected):
    assert resolve_price_limit_pct(code, name) == expected


def test_st_override_takes_precedence_over_board():
    assert resolve_price_limit_pct("300750", "ST宁德") == PRICE_LIMIT_PCT_ST
    assert resolve_price_limit_pct("920748", "*ST北交") == PRICE_LIMIT_PCT_ST


@pytest.mark.parametrize(
    ("pre_close", "limit_pct", "expected_up", "expected_down"),
    [
        (10.00, Decimal("0.10"), Decimal("11.00"), Decimal("9.00")),
        (10.00, Decimal("0.20"), Decimal("12.00"), Decimal("8.00")),
        (10.00, Decimal("0.30"), Decimal("13.00"), Decimal("7.00")),
        (10.00, Decimal("0.05"), Decimal("10.50"), Decimal("9.50")),
        # 四舍五入到分：10.05 * 1.10 = 11.055 -> 11.06
        (10.05, Decimal("0.10"), Decimal("11.06"), Decimal("9.05")),
        # 3.15 * 1.10 = 3.465 -> 3.47；3.15 * 0.90 = 2.835 -> 2.84
        (3.15, Decimal("0.10"), Decimal("3.47"), Decimal("2.84")),
        # 浮点常见值必须返回精确到分的 Decimal
        (1.10, Decimal("0.10"), Decimal("1.21"), Decimal("0.99")),
        (10.05, Decimal("0.20"), Decimal("12.06"), Decimal("8.04")),
    ],
)
def test_compute_limit_prices_uses_integer_cents(
    pre_close, limit_pct, expected_up, expected_down
):
    limit_up, limit_down = compute_limit_prices(pre_close, limit_pct)
    assert limit_up == expected_up
    assert limit_down == expected_down


def test_compute_limit_prices_accepts_percent_forms():
    assert compute_limit_prices("10.00", "10%") == (Decimal("11.00"), Decimal("9.00"))
    assert compute_limit_prices("10.00", 10) == (Decimal("11.00"), Decimal("9.00"))


@pytest.mark.parametrize("pre_close", [0, -1, "0", "-2.5"])
def test_compute_limit_prices_rejects_non_positive_pre_close(pre_close):
    with pytest.raises(ValueError):
        compute_limit_prices(pre_close, "0.10")


def _evaluate(price, *, code="600519", name="贵州茅台", pre_close=10.0, volume=100):
    return evaluate_bar_executability(
        stock_code=code,
        stock_name=name,
        trade_date=TRADE_DATE,
        open_price=price,
        high_price=price,
        low_price=price,
        close_price=price,
        volume=volume,
        pre_close=pre_close,
    )


def test_zero_volume_is_suspended():
    result = _evaluate(10.0, volume=0)

    assert result.status is ExecutabilityStatus.SUSPENDED
    assert result.reason == REASON_SUSPENDED
    assert result.can_buy is False
    assert result.can_sell is False
    assert result.tradable is False


def test_zero_volume_is_suspended_even_without_pre_close():
    result = evaluate_bar_executability(
        stock_code="600519",
        high_price=10.0,
        low_price=10.0,
        volume=0,
    )

    assert result.status is ExecutabilityStatus.SUSPENDED
    assert result.can_buy is False
    assert result.can_sell is False


def test_multiple_intraday_prices_are_tradable():
    result = evaluate_bar_executability(
        stock_code="600519",
        trade_date=TRADE_DATE,
        open_price=10.0,
        high_price=11.0,
        low_price=9.0,
        close_price=11.0,
        volume=100,
        pre_close=10.0,
    )

    assert result.status is ExecutabilityStatus.TRADABLE
    assert result.reason == REASON_TRADABLE
    assert result.can_buy is True
    assert result.can_sell is True


@pytest.mark.parametrize(
    ("code", "name", "pre_close", "price", "status", "reason", "can_buy", "can_sell"),
    [
        # 涨停封板：五个板块/ST 边界
        ("600519", "贵州茅台", 10.0, 11.0,
         ExecutabilityStatus.BUY_BLOCKED, REASON_LIMIT_UP_SEALED, False, True),
        ("300750", "宁德时代", 10.0, 12.0,
         ExecutabilityStatus.BUY_BLOCKED, REASON_LIMIT_UP_SEALED, False, True),
        ("688981", "中芯国际", 10.0, 12.0,
         ExecutabilityStatus.BUY_BLOCKED, REASON_LIMIT_UP_SEALED, False, True),
        ("920748", "北交所样本", 10.0, 13.0,
         ExecutabilityStatus.BUY_BLOCKED, REASON_LIMIT_UP_SEALED, False, True),
        ("600519", "ST德豪", 10.0, 10.5,
         ExecutabilityStatus.BUY_BLOCKED, REASON_LIMIT_UP_SEALED, False, True),
        # 跌停封板：五个板块/ST 边界
        ("600519", "贵州茅台", 10.0, 9.0,
         ExecutabilityStatus.SELL_BLOCKED, REASON_LIMIT_DOWN_SEALED, True, False),
        ("300750", "宁德时代", 10.0, 8.0,
         ExecutabilityStatus.SELL_BLOCKED, REASON_LIMIT_DOWN_SEALED, True, False),
        ("688981", "中芯国际", 10.0, 8.0,
         ExecutabilityStatus.SELL_BLOCKED, REASON_LIMIT_DOWN_SEALED, True, False),
        ("920748", "北交所样本", 10.0, 7.0,
         ExecutabilityStatus.SELL_BLOCKED, REASON_LIMIT_DOWN_SEALED, True, False),
        ("600519", "ST德豪", 10.0, 9.5,
         ExecutabilityStatus.SELL_BLOCKED, REASON_LIMIT_DOWN_SEALED, True, False),
        # 四舍五入后的涨停边界
        ("300750", "宁德时代", 10.05, 12.06,
         ExecutabilityStatus.BUY_BLOCKED, REASON_LIMIT_UP_SEALED, False, True),
    ],
)
def test_single_price_sealed_at_limit(
    code, name, pre_close, price, status, reason, can_buy, can_sell
):
    result = _evaluate(price, code=code, name=name, pre_close=pre_close, volume=100)

    assert result.status is status
    assert result.reason == reason
    assert result.can_buy is can_buy
    assert result.can_sell is can_sell


def test_single_price_below_limit_is_tradable():
    result = _evaluate(11.05, pre_close=10.05, volume=100)

    assert result.status is ExecutabilityStatus.TRADABLE
    assert result.can_buy is True
    assert result.can_sell is True


def test_single_price_without_pre_close_is_unknown():
    result = evaluate_bar_executability(
        stock_code="600519",
        high_price=10.0,
        low_price=10.0,
        volume=100,
    )

    assert result.status is ExecutabilityStatus.UNKNOWN
    assert result.reason == REASON_UNKNOWN_PRE_CLOSE
    assert result.can_buy is None
    assert result.can_sell is None


def test_single_price_with_invalid_pre_close_is_unknown():
    result = _evaluate(10.0, pre_close=0)

    assert result.status is ExecutabilityStatus.UNKNOWN
    assert result.reason == REASON_UNKNOWN_INVALID_PRE_CLOSE
    assert result.can_buy is None
    assert result.can_sell is None


def test_missing_intraday_range_is_unknown():
    result = evaluate_bar_executability(
        stock_code="600519",
        close_price=10.0,
        volume=100,
        pre_close=10.0,
    )

    assert result.status is ExecutabilityStatus.UNKNOWN
    assert result.reason == REASON_UNKNOWN_INTRADAY_RANGE
    assert result.can_buy is None
    assert result.can_sell is None


def test_missing_volume_is_unknown():
    result = evaluate_bar_executability(
        stock_code="600519",
        high_price=10.0,
        low_price=10.0,
        pre_close=10.0,
    )

    assert result.status is ExecutabilityStatus.UNKNOWN
    assert result.reason == REASON_UNKNOWN_VOLUME
    assert result.can_buy is None
    assert result.can_sell is None


def test_negative_volume_is_unknown():
    result = _evaluate(10.0, volume=-1)

    assert result.status is ExecutabilityStatus.UNKNOWN
    assert result.can_buy is None
    assert result.can_sell is None


def test_explicit_price_limit_pct_overrides_board_rule():
    result = evaluate_bar_executability(
        stock_code="600519",
        stock_name="贵州茅台",
        high_price=10.5,
        low_price=10.5,
        volume=100,
        pre_close=10.0,
        price_limit_pct=Decimal("0.05"),
    )

    assert result.status is ExecutabilityStatus.BUY_BLOCKED
    assert result.can_buy is False


def test_empty_stock_code_is_unknown():
    result = evaluate_bar_executability(stock_code="", volume=100)

    assert result.status is ExecutabilityStatus.UNKNOWN
    assert result.can_buy is None
    assert result.can_sell is None


def test_numpy_scalar_bar_values_are_supported():
    import numpy as np

    result = evaluate_bar_executability(
        stock_code="600519",
        high_price=np.float64(11.0),
        low_price=np.float64(11.0),
        volume=np.int64(100),
        pre_close=np.float64(10.0),
    )

    assert result.status is ExecutabilityStatus.BUY_BLOCKED
    assert result.can_buy is False
