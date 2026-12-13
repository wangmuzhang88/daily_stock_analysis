# -*- coding: utf-8 -*-
"""策略判定注入文本的测试：渲染、跳过规则与 fail-open。"""

from datetime import date, timedelta
from types import SimpleNamespace

from src.services.strategy_signal_context import (
    build_strategy_signal_summary,
    render_signal_summary,
)
from src.indicators.strategy_signals import StrategySignal


class FakeDB:
    def __init__(self, rows_by_code=None, exc=None):
        self._rows = rows_by_code or {}
        self._exc = exc

    def get_latest_data(self, code, days=300):  # noqa: ARG002
        if self._exc:
            raise self._exc
        return self._rows.get(code, [])


def _rows(bars, *, rising=True, descending=True):
    closes = []
    base = 10.0
    for index in range(bars):
        step = 0.05 if rising else -0.02
        closes.append(base + step * index)
    start = date(2026, 6, 1)
    records = []
    for index, close in enumerate(closes):
        records.append(
            SimpleNamespace(
                date=start + timedelta(days=index),
                open=close * 0.99,
                high=close * 1.01,
                low=close * 0.98,
                close=close,
                volume=1000.0 + index,
            )
        )
    return list(reversed(records)) if descending else records


def _db(*, with_index=False, bars=130, rising=True, exc=None):
    data = {"600123": _rows(bars, rising=rising)}
    if with_index:
        data["sh000300"] = _rows(bars, rising=True)
    return FakeDB(data, exc=exc)


def test_summary_contains_formula_verdicts_and_as_of():
    summary = build_strategy_signal_summary(
        "600123",
        db_manager=_db(with_index=True),
        report_language="zh",
    )

    assert summary is not None
    assert "策略机械判定" in summary
    assert "bull_trend" in summary
    assert "rsrs_momentum_timing" in summary
    assert "RSRS 基准：000300" in summary
    assert "数据截止" in summary


def test_gap_strategy_skipped_without_today_open():
    summary = build_strategy_signal_summary(
        "600123",
        db_manager=_db(with_index=True),
        report_language="zh",
        context={"today": {}},
    )

    assert "gap_down_limit_up_arb" in summary
    assert "跳过" in summary


def test_gap_strategy_rendered_when_today_open_present():
    summary = build_strategy_signal_summary(
        "600123",
        db_manager=_db(with_index=True),
        report_language="zh",
        context={"today": {"open": 11.0}},
    )

    assert "gap_down_limit_up_arb" in summary
    assert "持仓" not in summary  # 注入文本不臆造持仓信息


def test_summary_falls_back_to_self_basis_without_index():
    summary = build_strategy_signal_summary(
        "600123",
        db_manager=_db(with_index=False),
        report_language="zh",
    )

    assert "RSRS 基准：个股自身（近似）" in summary


def test_summary_returns_none_when_db_raises():
    summary = build_strategy_signal_summary(
        "600123",
        db_manager=_db(exc=RuntimeError("db locked")),
        report_language="zh",
    )

    assert summary is None


def test_summary_returns_none_when_history_too_short():
    summary = build_strategy_signal_summary(
        "600123",
        db_manager=_db(bars=10),
        report_language="zh",
    )

    assert summary is None


def test_english_labels():
    summary = build_strategy_signal_summary(
        "600123",
        db_manager=_db(with_index=True),
        report_language="en",
    )

    assert "Mechanical Strategy Signals" in summary
    assert "as of" in summary


def test_render_returns_empty_string_without_signals():
    assert render_signal_summary([], report_language="zh") == ""


def test_render_includes_score_delta():
    signal = StrategySignal(
        strategy="bull_trend",
        triggered=True,
        verdict="多头结构成立",
        score_delta=12,
        reasons=("MA5 >= MA10 >= MA20",),
    )

    text = render_signal_summary([signal], report_language="zh")

    assert "+12" in text
    assert "触发" in text
