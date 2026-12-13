# -*- coding: utf-8 -*-
"""策略信号 golden 测试：固定日线序列 -> 固定判定。"""

import numpy as np
import pandas as pd

from src.indicators.strategy_signals import (
    bull_trend_signal,
    gap_down_limit_up_signal,
    rsrs_momentum_signal,
)


def _frame(closes, *, volume=1000.0, spread=0.01):
    closes = np.asarray(closes, dtype=float)
    return pd.DataFrame(
        {
            "open": closes * (1 - spread / 2),
            "high": closes * (1 + spread),
            "low": closes * (1 - spread),
            "close": closes,
            "volume": np.full(len(closes), volume, dtype=float),
        }
    )


def test_bull_trend_triggers_on_stacked_moving_averages():
    signal = bull_trend_signal(_frame(np.linspace(10, 12, 40)))

    assert signal.triggered is True
    assert signal.score_delta >= 12
    assert any("多头结构成立" in reason for reason in signal.reasons)
    assert signal.metrics["ma5"] > signal.metrics["ma10"] > signal.metrics["ma20"]


def test_bull_trend_flags_breakdown_below_ma20():
    signal = bull_trend_signal(_frame(np.linspace(20, 10, 40)))

    assert signal.triggered is False
    assert signal.score_delta == -12
    assert any("跌破 MA20" in reason for reason in signal.reasons)


def test_bull_trend_reports_insufficient_history():
    signal = bull_trend_signal(_frame(np.linspace(10, 10.5, 10)))

    assert signal.triggered is False
    assert signal.score_delta == 0
    assert "数据不足" in signal.verdict


def _wave_frame(length=200, *, rising=True):
    steps = np.arange(length, dtype=float)
    base = 10 + (0.15 * steps if rising else -0.02 * steps)
    closes = base + np.sin(steps / 3.0)
    frame = _frame(closes, spread=0.012)
    frame["high"] = frame["high"] + np.cos(steps / 5.0)
    frame["low"] = frame["low"] - np.cos(steps / 5.0)
    return frame


def test_rsrs_allows_entry_in_rising_environment():
    signal = rsrs_momentum_signal(_wave_frame(rising=True))

    assert isinstance(signal.metrics["rsrs"], float)
    assert signal.metrics["momentum"] > 0
    assert signal.score_delta == 10
    assert signal.triggered is True


def test_rsrs_penalises_falling_momentum():
    signal = rsrs_momentum_signal(_wave_frame(rising=False))

    assert signal.metrics["momentum"] < 0
    assert signal.score_delta == -12
    assert signal.triggered is False


def test_rsrs_marks_approximate_window_when_history_is_short():
    signal = rsrs_momentum_signal(_wave_frame(length=120, rising=True))

    assert signal.metrics["window_bars"] < 600
    assert signal.metrics["approx_window"] is True


def _gap_down_frame(bars=260):
    closes = np.linspace(20.0, 10.0, bars - 1)
    closes = np.append(closes, 11.0)  # 昨日涨停：10.0 -> 11.0
    frame = _frame(closes, spread=0.02)
    frame.loc[frame.index[-1], "high"] = 11.0
    frame.loc[frame.index[-1], "low"] = 10.6
    frame.loc[frame.index[-1], "open"] = 10.5
    return frame


def test_gap_down_limit_up_triggers_with_valid_open():
    signal = gap_down_limit_up_signal(
        _gap_down_frame(), today_open=11.0 * 0.965, code="600123", name="示例股份"
    )

    assert signal.triggered is True
    assert signal.score_delta == 10
    assert signal.metrics["board_count_10d"] == 1
    assert signal.metrics["relative_position"] <= 0.5


def test_gap_down_rejects_excessive_gap():
    signal = gap_down_limit_up_signal(
        _gap_down_frame(), today_open=11.0 * 0.90, code="600123", name="示例股份"
    )

    assert signal.triggered is False
    assert signal.verdict.startswith("不可做")
    assert any("过度" in reason for reason in signal.reasons)


def test_gap_down_excludes_growth_board_codes():
    signal = gap_down_limit_up_signal(
        _gap_down_frame(), today_open=11.0 * 0.965, code="300123", name="例创股份"
    )

    assert signal.triggered is False
    assert any("创业板" in reason for reason in signal.reasons)


def test_gap_down_excludes_new_listings():
    signal = gap_down_limit_up_signal(
        _gap_down_frame(bars=120), today_open=11.0 * 0.965, code="600123", name="示例股份"
    )

    assert signal.triggered is False
    assert any("次新股" in reason for reason in signal.reasons)
