# -*- coding: utf-8 -*-
"""Tests for prev_analysis_evaluator."""

import json
from datetime import date, datetime
from types import SimpleNamespace

from src.services.prev_analysis_evaluator import build_prev_analysis_evaluation


def _bar(day: str, *, open_: float, high: float, low: float, close: float):
    return SimpleNamespace(
        date=date.fromisoformat(day),
        open=open_,
        high=high,
        low=low,
        close=close,
    )


class FakeDB:
    def __init__(self, records):
        self.records = records

    def get_analysis_history(self, code=None, days=30, limit=50, exclude_query_id=None):
        return list(self.records)[:limit]


class FakeRepo:
    def __init__(self, bars_by_code=None, start_by_code=None):
        self.bars_by_code = bars_by_code or {}
        self.start_by_code = start_by_code or {}

    def get_forward_bars(self, *, code, analysis_date, eval_window_days):
        bars = [
            bar
            for bar in self.bars_by_code.get(code, [])
            if bar.date > analysis_date
        ]
        return bars[:eval_window_days]

    def get_start_daily(self, *, code, analysis_date):
        return self.start_by_code.get(code)


def _record(
    *,
    record_id=1,
    code="600519",
    name="贵州茅台",
    report_type="stock",
    query_id="q-prev",
    created_at=datetime(2026, 11, 24, 15, 0),
    raw_result=None,
    context_snapshot=None,
):
    return SimpleNamespace(
        id=record_id,
        query_id=query_id,
        code=code,
        name=name,
        report_type=report_type,
        created_at=created_at,
        raw_result=json.dumps(raw_result or {}, ensure_ascii=False),
        context_snapshot=json.dumps(context_snapshot or {}, ensure_ascii=False),
    )


def _build(repo, record, **kwargs):
    return build_prev_analysis_evaluation(
        db=FakeDB([record]),
        code=record.code,
        report_type=record.report_type,
        current_query_id="q-current",
        stock_repo=repo,
        **kwargs,
    )


BARS = [
    _bar("2026-11-25", open_=100, high=104, low=99, close=103),
    _bar("2026-11-26", open_=103, high=111, low=102, close=110),
]


def _stock_raw(action="buy", ideal_buy=100, take_profit=110, stop_loss=95):
    return {
        "code": "600519",
        "name": "贵州茅台",
        "action": action,
        "dashboard": {
            "battle_plan": {
                "sniper_points": {
                    "ideal_buy": ideal_buy,
                    "take_profit": take_profit,
                    "stop_loss": stop_loss,
                }
            }
        },
    }


def test_stock_full_hit_scores_high():
    repo = FakeRepo(
        bars_by_code={"600519": BARS},
        start_by_code={"600519": SimpleNamespace(close=100.0)},
    )
    result = _build(repo, _record(raw_result=_stock_raw()))

    evaluation = result["prev_evaluation"]
    assert evaluation["basis"] == "full"
    assert evaluation["score"] == 90
    assert evaluation["level"] == "high"
    assert evaluation["direction"]["hit"] is True
    assert evaluation["price"]["ideal_buy_hit"] is True
    assert evaluation["price"]["take_profit_hit"] is True
    assert evaluation["price"]["stop_loss_breached"] is False
    assert evaluation["target"]["progress"] == 1.0
    assert evaluation["window"]["trade_days"] == 2
    assert evaluation["penalties"] == []


def test_stock_direction_miss_and_stop_loss_breached():
    repo = FakeRepo(
        bars_by_code={
            "600519": [
                _bar("2026-11-25", open_=100, high=101, low=90, close=92),
            ]
        },
        start_by_code={"600519": SimpleNamespace(close=100.0)},
    )
    raw = _stock_raw(ideal_buy=100, take_profit=120, stop_loss=95)
    result = _build(repo, _record(raw_result=raw))

    evaluation = result["prev_evaluation"]
    assert evaluation["direction"]["hit"] is False
    assert evaluation["score"] == 1
    assert evaluation["level"] == "low"
    assert "方向未命中" in evaluation["penalties"]
    assert "未达目标价" in evaluation["penalties"]
    assert "击穿止损位" in evaluation["penalties"]


def test_stock_without_price_plan_uses_direction_only():
    repo = FakeRepo(
        bars_by_code={
            "600519": [_bar("2026-11-25", open_=100, high=100, low=98, close=98.5)]
        },
        start_by_code={"600519": SimpleNamespace(close=100.0)},
    )
    result = _build(repo, _record(raw_result={"action": "hold"}))

    evaluation = result["prev_evaluation"]
    assert evaluation["basis"] == "direction_only"
    assert evaluation["score"] == 100
    assert evaluation["price"]["ideal_buy"] is None
    assert evaluation["target"]["progress"] is None


def test_missing_forward_bars_returns_empty():
    repo = FakeRepo(start_by_code={"600519": SimpleNamespace(close=100.0)})
    assert _build(repo, _record(raw_result=_stock_raw())) == {}


def test_previous_stock_report_matches_across_analysis_modes():
    repo = FakeRepo(
        bars_by_code={"600519": BARS},
        start_by_code={"600519": SimpleNamespace(close=100.0)},
    )
    result = build_prev_analysis_evaluation(
        db=FakeDB([_record(report_type="full", raw_result=_stock_raw())]),
        code="600519",
        report_type="simple",
        current_query_id="q-current",
        stock_repo=repo,
    )
    assert result["prev_evaluation"]["basis"] == "full"


def test_missing_previous_report_returns_empty():
    result = build_prev_analysis_evaluation(
        db=FakeDB([]),
        code="600519",
        report_type="stock",
        current_query_id="q-current",
        stock_repo=FakeRepo(),
    )
    assert result == {}


def test_recent_evaluations_capped_and_deduped():
    recent = [
        {"report_id": index, "score": 50, "direction_hit": True} for index in range(1, 13)
    ]
    repo = FakeRepo(
        bars_by_code={"600519": BARS},
        start_by_code={"600519": SimpleNamespace(close=100.0)},
    )
    record = _record(
        record_id=13,
        raw_result=_stock_raw(),
        context_snapshot={"recent_evaluations": recent},
    )
    result = _build(repo, record)

    evaluations = result["recent_evaluations"]
    assert len(evaluations) == 10
    assert evaluations[0]["report_id"] == 13
    assert len({item["report_id"] for item in evaluations}) == 10


def _market_payload(indices, status="green"):
    return {
        "market_light": {"status": status},
        "indices": indices,
    }


def test_market_review_uses_market_light_and_current_snapshot():
    previous = _market_payload(
        [
            {"code": "sh000001", "name": "上证指数", "current": 3000.0},
            {"code": "sz399006", "name": "创业板指", "current": 2000.0},
        ]
    )
    current = _market_payload(
        [
            {"code": "sh000001", "name": "上证指数", "current": 3030.0},
            {"code": "sz399006", "name": "创业板指", "current": 1980.0},
        ]
    )
    record = _record(
        code="MARKET",
        name="大盘复盘",
        report_type="market_review",
        raw_result={},
        context_snapshot={
            "market_review_region": "cn",
            "market_review_payload": previous,
        },
    )
    result = build_prev_analysis_evaluation(
        db=FakeDB([record]),
        code="MARKET",
        report_type="market_review",
        current_query_id="q-current",
        current_payload=current,
        stock_repo=FakeRepo(),
        region="cn",
    )

    evaluation = result["prev_evaluation"]
    assert evaluation["basis"] == "direction_only"
    assert evaluation["score"] == 50
    assert evaluation["level"] == "medium"
    assert evaluation["window"]["trade_days"] == 1
    assert evaluation["price"]["ideal_buy"] is None
    assert [item["hit"] for item in evaluation["direction"]["detail"]] == [True, False]


def test_market_review_with_unchanged_snapshot_returns_empty():
    payload = _market_payload(
        [{"code": "sh000001", "name": "上证指数", "current": 3000.0}]
    )
    record = _record(
        code="MARKET",
        report_type="market_review",
        raw_result={},
        context_snapshot={
            "market_review_region": "cn",
            "market_review_payload": payload,
        },
    )
    result = build_prev_analysis_evaluation(
        db=FakeDB([record]),
        code="MARKET",
        report_type="market_review",
        current_query_id="q-current",
        current_payload=payload,
        stock_repo=FakeRepo(),
        region="cn",
    )
    assert result == {}


def test_market_review_without_market_light_returns_empty():
    record = _record(
        code="MARKET",
        report_type="market_review",
        raw_result={},
        context_snapshot={
            "market_review_region": "cn",
            "market_review_payload": {
                "indices": [{"code": "sh000001", "name": "上证指数", "current": 3000.0}]
            },
        },
    )
    result = build_prev_analysis_evaluation(
        db=FakeDB([record]),
        code="MARKET",
        report_type="market_review",
        current_query_id="q-current",
        current_payload={},
        stock_repo=FakeRepo(),
        region="cn",
    )
    assert result == {}


def test_market_review_without_end_values_returns_empty():
    previous = _market_payload(
        [{"code": "sh000001", "name": "上证指数", "current": 3000.0}]
    )
    record = _record(
        code="MARKET",
        report_type="market_review",
        raw_result={},
        context_snapshot={
            "market_review_region": "cn",
            "market_review_payload": previous,
        },
    )
    result = build_prev_analysis_evaluation(
        db=FakeDB([record]),
        code="MARKET",
        report_type="market_review",
        current_query_id="q-current",
        current_payload=_market_payload([]),
        stock_repo=FakeRepo(),
        region="cn",
    )
    assert result == {}
