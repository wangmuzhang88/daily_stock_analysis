# -*- coding: utf-8 -*-
"""热点聚合服务测试：热榜 / 持仓 / 最近建议 三条链路的交叉与降级。"""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from src.services import hot_topic_service
from src.services.hot_topic_service import HotTopicService


class FakeDataManager:
    def __init__(self, rows=None, exc=None):
        self._rows = rows or []
        self._exc = exc

    def get_hot_stocks(self, n):
        if self._exc:
            raise self._exc
        return self._rows[:n]


class FakePortfolioService:
    def __init__(self, holdings=None, exc=None):
        self._holdings = holdings or {}
        self._exc = exc

    def get_portfolio_snapshot(self, **kwargs):  # noqa: ARG002
        if self._exc:
            raise self._exc
        positions = [{"symbol": symbol, "quantity": quantity} for symbol, quantity in self._holdings.items()]
        return {"accounts": [{"positions": positions}]}


class FakeDB:
    def __init__(self, records=None, exc=None):
        self._records = records or []
        self._exc = exc

    def get_analysis_history(self, **kwargs):  # noqa: ARG002
        if self._exc:
            raise self._exc
        return self._records


def _record(code, advice, when, score=66.0, summary="摘要"):
    return SimpleNamespace(
        code=code,
        operation_advice=advice,
        sentiment_score=score,
        analysis_summary=summary,
        created_at=when,
    )


@pytest.fixture(autouse=True)
def _clear_cache():
    hot_topic_service.reset_cache()
    yield
    hot_topic_service.reset_cache()


def _service(rows=None, holdings=None, records=None, rows_exc=None, holdings_exc=None, db_exc=None):
    return HotTopicService(
        data_manager=FakeDataManager(rows or [], exc=rows_exc),
        portfolio_service=FakePortfolioService(holdings or {}, exc=holdings_exc),
        db_manager=FakeDB(records or [], exc=db_exc),
    )


def test_snapshot_marks_holdings_and_advice():
    service = _service(
        rows=[
            {"rank": 1, "code": "600519", "name": "贵州茅台", "change_pct": "1.23", "source": "东方财富人气榜"},
            {"rank": 2, "code": "002922", "name": "伊戈尔", "change_pct": -0.39, "source": "东方财富人气榜"},
        ],
        holdings={"sz002922": 1000.0},
        records=[_record("002922", "观望", datetime(2026, 12, 3, 15, 10))],
    )

    snapshot = service.build_snapshot(limit=10)

    assert snapshot["status"] == "ok"
    assert snapshot["source"] == "东方财富人气榜"
    first, second = snapshot["items"]
    assert first["held"] is False
    assert first["latest_advice"] is None
    assert first["change_pct"] == 1.23
    assert second["held"] is True
    assert second["held_quantity"] == 1000.0
    assert second["latest_advice"]["operation_advice"] == "观望"
    assert second["latest_advice"]["date"] == "2026-12-03"


def test_latest_advice_wins_when_multiple_records():
    older = _record("600519", "买入", datetime(2026, 12, 1, 15, 0))
    newer = _record("600519", "持有", datetime(2026, 12, 3, 15, 0))
    service = _service(
        rows=[{"rank": 1, "code": "600519", "name": "贵州茅台", "change_pct": 1.0}],
        records=[older, newer],
    )

    item = service.build_snapshot(limit=5)["items"][0]

    assert item["latest_advice"]["operation_advice"] == "持有"


def test_snapshot_unavailable_when_hot_rows_empty():
    snapshot = _service(rows=[]).build_snapshot(limit=10)

    assert snapshot["status"] == "unavailable"
    assert snapshot["items"] == []
    assert snapshot["warnings"]


def test_snapshot_unavailable_when_hot_source_raises():
    snapshot = _service(rows_exc=RuntimeError("upstream 502")).build_snapshot(limit=10)

    assert snapshot["status"] == "unavailable"


def test_holdings_failure_degrades_without_blocking_items():
    service = _service(
        rows=[{"rank": 1, "code": "600519", "name": "贵州茅台", "change_pct": 1.0}],
        holdings_exc=RuntimeError("db locked"),
    )

    snapshot = service.build_snapshot(limit=10)

    assert snapshot["status"] == "ok"
    assert snapshot["items"][0]["held"] is False
    assert any("持仓读取失败" in warning for warning in snapshot["warnings"])


def test_advice_failure_degrades_without_blocking_items():
    service = _service(
        rows=[{"rank": 1, "code": "600519", "name": "贵州茅台", "change_pct": 1.0}],
        db_exc=RuntimeError("db error"),
    )

    snapshot = service.build_snapshot(limit=10)

    assert snapshot["status"] == "ok"
    assert snapshot["items"][0]["latest_advice"] is None
    assert any("最近分析记录读取失败" in warning for warning in snapshot["warnings"])


def test_snapshot_reuses_cache_within_ttl():
    calls = {"count": 0}

    class CountingDataManager(FakeDataManager):
        def get_hot_stocks(self, n):
            calls["count"] += 1
            return super().get_hot_stocks(n)

    service = HotTopicService(
        data_manager=CountingDataManager([{"rank": 1, "code": "600519", "name": "贵州茅台", "change_pct": 1.0}]),
        portfolio_service=FakePortfolioService(),
        db_manager=FakeDB(),
    )

    service.build_snapshot(limit=10)
    service.build_snapshot(limit=10)

    assert calls["count"] == 1


def test_advice_lookback_window_is_bounded():
    stale = _record("600519", "卖出", datetime(2026, 1, 1, 15, 0))
    service = _service(
        rows=[{"rank": 1, "code": "600519", "name": "贵州茅台", "change_pct": 1.0}],
        records=[stale, _record("600519", "持有", datetime.now() - timedelta(hours=1))],
    )

    item = service.build_snapshot(limit=5)["items"][0]

    assert item["latest_advice"]["operation_advice"] == "持有"
