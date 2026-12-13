# -*- coding: utf-8 -*-
"""散户情绪指数服务单测（不联网，全部使用 fake data manager）。"""

from types import SimpleNamespace

import pytest

from src.services import retail_sentiment_service as service_module
from src.services.retail_sentiment_service import (
    DEFAULT_ETF_CODES,
    RetailSentimentService,
)


class _FakeQuote:
    def __init__(self, change_pct, name=""):
        self.change_pct = change_pct
        self.name = name


class _FakeDataManager:
    def __init__(self, hot_rows=None, etf=None):
        self.hot_rows = list(hot_rows or [])
        self.etf = dict(etf or {})
        self.hot_calls = 0
        self.etf_calls = 0

    def get_hot_stocks(self, n=10):
        self.hot_calls += 1
        return self.hot_rows[:n]

    def get_realtime_quote(self, stock_code):
        self.etf_calls += 1
        value = self.etf.get(stock_code)
        if isinstance(value, Exception):
            raise value
        return value


def _config(enabled=True):
    return SimpleNamespace(retail_sentiment_enabled=enabled)


def _rows(*changes, source="东方财富人气榜"):
    return [
        {
            "rank": index + 1,
            "code": f"60000{index}",
            "name": f"测试{index}",
            "change_pct": change,
            "source": source,
        }
        for index, change in enumerate(changes)
    ]


@pytest.fixture(autouse=True)
def _clear_snapshot_cache():
    service_module.reset_cache()
    yield
    service_module.reset_cache()


def _build(manager, *, options=None, overview=None):
    service = RetailSentimentService(data_manager=manager, config=_config(True))
    return service.build_snapshot(overview=overview, **(options or {}))


def test_disabled_by_default_returns_none_without_requests():
    manager = _FakeDataManager(hot_rows=_rows(1.0))
    service = RetailSentimentService(data_manager=manager, config=_config(False))

    assert service.build_snapshot() is None
    assert service.build_context_line() == ""
    assert manager.hot_calls == 0
    assert manager.etf_calls == 0


def test_empty_hot_list_returns_none():
    manager = _FakeDataManager(hot_rows=[])

    assert _build(manager) is None


def test_rows_without_change_pct_return_none():
    manager = _FakeDataManager(hot_rows=_rows(None, None))

    assert _build(manager) is None


def test_index_equals_attention_score_without_breadth():
    manager = _FakeDataManager(hot_rows=_rows(5.0, 3.0, -2.0), etf={})

    snapshot = _build(manager)

    assert snapshot is not None
    assert snapshot["status"] == "ok"
    assert snapshot["index"] == pytest.approx(59.76, abs=0.01)
    assert snapshot["index"] == pytest.approx(snapshot["attention_score"], abs=0.01)
    assert snapshot["level_code"] == "neutral"
    assert snapshot["components"]["hot_stock_count"] == 3
    assert "market_up_ratio" not in snapshot["components"]
    assert snapshot["buy_index"] == 0.0
    assert snapshot["sell_index"] == pytest.approx(19.53, abs=0.01)
    assert snapshot["buy_sell_ratio"] == 0.0
    assert snapshot["source"] == "东方财富人气榜"


def test_breadth_components_blend_into_index():
    manager = _FakeDataManager(hot_rows=_rows(5.0, 3.0, -2.0), etf={})
    overview = SimpleNamespace(up_count=600, down_count=400, limit_up_count=20)

    snapshot = _build(manager, overview=overview)

    assert snapshot["attention_score"] == pytest.approx(52.3, abs=0.01)
    assert snapshot["index"] == pytest.approx(54.61, abs=0.01)
    assert snapshot["level_code"] == "neutral"
    assert snapshot["components"]["market_up_ratio"] == 0.6
    assert snapshot["components"]["limit_up_ratio"] == 0.02


@pytest.mark.parametrize(
    ("index", "level_code"),
    [
        (0.0, "extreme_fear"),
        (19.99, "extreme_fear"),
        (20.0, "fear"),
        (39.99, "fear"),
        (40.0, "neutral"),
        (59.99, "neutral"),
        (60.0, "greedy"),
        (79.99, "greedy"),
        (80.0, "extreme_greed"),
        (100.0, "extreme_greed"),
    ],
)
def test_level_boundaries(index, level_code):
    assert RetailSentimentService._classify(index)[0] == level_code


def test_extreme_changes_are_clamped():
    greedy = _build(_FakeDataManager(hot_rows=_rows(30.0, 25.0), etf={}))
    assert greedy["index"] == 100.0
    assert greedy["sell_index"] == 100.0
    assert greedy["buy_index"] == 0.0
    assert greedy["level_code"] == "extreme_greed"

    service_module.reset_cache()
    panic = _build(_FakeDataManager(hot_rows=_rows(-30.0, -25.0), etf={}))
    assert panic["index"] == 0.0
    assert panic["buy_index"] == 100.0
    assert panic["sell_index"] == 0.0
    assert panic["buy_sell_ratio"] is None
    assert panic["level_code"] == "extreme_fear"


def test_neutral_index_has_zero_buy_and_sell_index():
    snapshot = _build(_FakeDataManager(hot_rows=_rows(1.0, -1.0), etf={}))

    assert snapshot["index"] == 50.0
    assert snapshot["buy_index"] == 0.0
    assert snapshot["sell_index"] == 0.0
    assert snapshot["buy_sell_ratio"] is None
    assert snapshot["extremity_score"] == 0.0


def test_etf_failures_degrade_without_failing_snapshot():
    manager = _FakeDataManager(
        hot_rows=_rows(2.0),
        etf={
            "513100": _FakeQuote(1.2, "纳指ETF"),
            "518880": RuntimeError("quote unavailable"),
            "515880": _FakeQuote(None, "通信ETF"),
            "512480": _FakeQuote(-0.5, "半导体ETF"),
        },
    )

    snapshot = _build(manager)

    status_by_code = {item["code"]: item["status"] for item in snapshot["etf_items"]}
    assert [item["code"] for item in snapshot["etf_items"]] == list(DEFAULT_ETF_CODES)
    assert status_by_code["513100"] == "ok"
    assert status_by_code["518880"] == "unavailable"
    assert status_by_code["515880"] == "unavailable"
    assert status_by_code["512480"] == "ok"
    assert snapshot["status"] == "ok"
    assert snapshot["warnings"]


def test_snapshot_cache_avoids_repeated_external_calls():
    manager = _FakeDataManager(
        hot_rows=_rows(1.5),
        etf={code: _FakeQuote(0.3, code) for code in DEFAULT_ETF_CODES},
    )
    service = RetailSentimentService(data_manager=manager, config=_config(True))

    first = service.build_snapshot()
    second = service.build_snapshot()

    assert first is not None and second is not None
    assert manager.hot_calls == 1
    assert manager.etf_calls == len(DEFAULT_ETF_CODES)

    service.build_snapshot(include_etf=False)
    assert manager.etf_calls == len(DEFAULT_ETF_CODES)


def test_context_line_is_empty_without_data_and_compact_with_data():
    assert RetailSentimentService(
        data_manager=_FakeDataManager(hot_rows=[]), config=_config(True)
    ).build_context_line() == ""

    service_module.reset_cache()
    line = RetailSentimentService(
        data_manager=_FakeDataManager(hot_rows=_rows(5.0, 3.0, -2.0), etf={}),
        config=_config(True),
    ).build_context_line()

    assert "散户情绪指数" in line
    assert "买入指数" in line
    assert "\n" not in line
