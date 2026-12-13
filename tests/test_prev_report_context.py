# -*- coding: utf-8 -*-
"""Tests for the previous-report prompt context used as a scoring reference."""

import json
from datetime import datetime
from types import SimpleNamespace

from src.services.prev_analysis_evaluator import build_previous_report_context


class FakeDB:
    def __init__(self, records):
        self.records = records

    def get_analysis_history(self, code=None, days=30, limit=50, **kwargs):
        return list(self.records)[:limit]


def _record(
    *,
    record_id=1,
    code="600685",
    name="中船防务",
    report_type="stock",
    query_id="q-prev",
    created_at=datetime(2026, 12, 2, 21, 0),
    operation_advice="观望",
    sentiment_score=45,
    trend_prediction="震荡",
    analysis_summary="MA20 仍下行，量能不足，属超跌修复。",
    ideal_buy=23.8,
    stop_loss=23.3,
    take_profit=25.5,
    current_price=23.76,
):
    return SimpleNamespace(
        id=record_id,
        query_id=query_id,
        code=code,
        name=name,
        report_type=report_type,
        created_at=created_at,
        operation_advice=operation_advice,
        sentiment_score=sentiment_score,
        trend_prediction=trend_prediction,
        analysis_summary=analysis_summary,
        ideal_buy=ideal_buy,
        stop_loss=stop_loss,
        take_profit=take_profit,
        raw_result=json.dumps({"current_price": current_price}, ensure_ascii=False),
        context_snapshot=json.dumps({}, ensure_ascii=False),
    )


def _build(record, **kwargs):
    kwargs.setdefault("now", datetime(2026, 12, 3, 8, 0))
    return build_previous_report_context(
        db=FakeDB([record]),
        code=record.code,
        current_query_id="q-current",
        **kwargs,
    )


def test_builds_block_with_previous_conclusion_and_levels():
    block = _build(_record(), current_price=24.03)

    assert block is not None
    assert "上一份分析报告" in block
    assert "观望" in block
    assert "评分 45" in block
    assert "23.3" in block and "25.5" in block
    assert "MA20 仍下行" in block
    # 上次报告价 23.76 → 今日 24.03
    assert "+1.14%" in block
    assert "维持理由" in block
    assert "方向反转" in block


def test_english_block_for_en_reports():
    block = _build(_record(), current_price=24.03, report_language="en")

    assert block is not None
    assert "Previous Analysis Report" in block
    assert "Scoring requirements" in block


def test_skips_record_created_by_current_query():
    stale = _record(record_id=9, query_id="q-current", analysis_summary="本次查询自己的记录")
    previous = _record(record_id=8, query_id="q-prev")

    block = build_previous_report_context(
        db=FakeDB([stale, previous]),
        code="600685",
        current_query_id="q-current",
        now=datetime(2026, 12, 3, 8, 0),
    )

    assert block is not None
    assert "本次查询自己的记录" not in block


def test_expired_record_is_not_injected():
    old = _record(created_at=datetime(2026, 11, 20, 15, 0))

    assert _build(old, current_price=24.03) is None


def test_market_review_record_is_ignored():
    market = _record(report_type="market_review")

    assert _build(market, current_price=24.03) is None


def test_disabled_by_env(monkeypatch):
    monkeypatch.setenv("PREV_REPORT_CONTEXT_ENABLED", "0")

    assert _build(_record(), current_price=24.03) is None


def test_record_without_conclusion_is_ignored():
    empty = _record(operation_advice=None, analysis_summary=None)

    assert _build(empty, current_price=24.03) is None


def test_window_can_be_extended_by_env(monkeypatch):
    monkeypatch.setenv("PREV_REPORT_CONTEXT_MAX_DAYS", "30")
    older = _record(created_at=datetime(2026, 11, 20, 15, 0))

    assert _build(older, current_price=24.03) is not None


def test_window_shorter_than_env_rejects_older_record(monkeypatch):
    monkeypatch.setenv("PREV_REPORT_CONTEXT_MAX_DAYS", "1")
    three_days_ago = _record(created_at=datetime(2026, 11, 30, 9, 0))

    assert _build(three_days_ago, current_price=24.03) is None


def test_invalid_window_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("PREV_REPORT_CONTEXT_MAX_DAYS", "abc")
    older = _record(created_at=datetime(2026, 11, 20, 15, 0))

    # 回退默认 7 天，因此 13 天前的报告仍不注入
    assert _build(older, current_price=24.03) is None


def test_out_of_range_window_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("PREV_REPORT_CONTEXT_MAX_DAYS", "0")
    older = _record(created_at=datetime(2026, 11, 20, 15, 0))

    assert _build(older, current_price=24.03) is None
