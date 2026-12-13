# -*- coding: utf-8 -*-
"""Tests for the four-state market data quality checks."""

from datetime import date

import pandas as pd
import pytest

from src.services.market_data_quality import (
    DEFAULT_CHECKS,
    DataQualityContext,
    DataQualityIssue,
    DataQualityStatus,
    check_market_data_quality,
)

D1 = date(2026, 1, 5)
D2 = date(2026, 1, 6)
D3 = date(2026, 1, 7)


def _bar(day, *, open_=10.0, high=10.5, low=9.5, close=10.2, volume=1000):
    return {
        "date": day,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


def _three_day_bars():
    return [_bar(D1), _bar(D2), _bar(D3)]


def test_valid_data_with_calendar_passes():
    report = check_market_data_quality(
        _three_day_bars(),
        context=DataQualityContext(
            stock_code="600519",
            start_date=D1,
            end_date=D3,
            expected_trading_dates=(D1, D2, D3),
        ),
    )

    assert report.status is DataQualityStatus.PASS
    assert report.reasons == ()
    assert report.checked_rows == 3


def test_single_day_request_passes_without_calendar():
    report = check_market_data_quality(
        [_bar(D1)],
        context=DataQualityContext(start_date=D1, end_date=D1, min_rows=1),
    )

    assert report.status is DataQualityStatus.PASS


def test_empty_data_fails():
    report = check_market_data_quality([], context=DataQualityContext())

    assert report.status is DataQualityStatus.FAIL
    assert any(issue.code == "empty_data" for issue in report.issues)


def test_insufficient_rows_warns():
    report = check_market_data_quality(
        [_bar(D1)],
        context=DataQualityContext(start_date=D1, end_date=D1, min_rows=2),
    )

    assert report.status is DataQualityStatus.WARN
    assert any(issue.code == "insufficient_rows" for issue in report.issues)


def test_missing_key_field_fails():
    bars = _three_day_bars()
    for bar in bars:
        del bar["close"]

    report = check_market_data_quality(bars)

    assert report.status is DataQualityStatus.FAIL
    assert any(issue.code == "missing_field:close" for issue in report.issues)


@pytest.mark.parametrize(
    ("mutator", "expected_code"),
    [
        (lambda bars: bars[0].__setitem__("close", -1.0), "negative_price"),
        (lambda bars: bars[0].__setitem__("volume", -100), "negative_volume"),
        (
            lambda bars: [
                bar.update({"open": 0, "high": 0, "low": 0, "close": 0})
                for bar in bars
            ],
            "zero_price",
        ),
        (lambda bars: [bar.__setitem__("volume", 0) for bar in bars], "zero_volume"),
    ],
)
def test_abnormal_price_and_volume_fail(mutator, expected_code):
    bars = _three_day_bars()
    mutator(bars)

    report = check_market_data_quality(bars)

    assert report.status is DataQualityStatus.FAIL
    assert any(issue.code == expected_code for issue in report.issues)


def test_requested_range_but_single_day_returned_fails():
    report = check_market_data_quality(
        [_bar(D2)],
        context=DataQualityContext(start_date=D1, end_date=D3),
    )

    assert report.status is DataQualityStatus.FAIL
    assert any(issue.code == "single_day_for_range" for issue in report.issues)


def test_returned_date_outside_requested_range_fails():
    report = check_market_data_quality(
        [_bar(D1), _bar(D3)],
        context=DataQualityContext(start_date=D1, end_date=D2),
    )

    assert report.status is DataQualityStatus.FAIL
    assert any(
        issue.code == "date_out_of_requested_range" for issue in report.issues
    )


def test_missing_trading_day_warns():
    report = check_market_data_quality(
        [_bar(D1), _bar(D3)],
        context=DataQualityContext(expected_trading_dates=(D1, D2, D3)),
    )

    assert report.status is DataQualityStatus.WARN
    assert any(issue.code == "missing_trading_dates" for issue in report.issues)


def test_duplicate_dates_warn():
    report = check_market_data_quality(
        [_bar(D1), _bar(D1), _bar(D2)],
        context=DataQualityContext(expected_trading_dates=(D1, D2)),
    )

    assert report.status is DataQualityStatus.WARN
    assert any(issue.code == "duplicate_dates" for issue in report.issues)


def test_range_without_calendar_skips_instead_of_passing():
    report = check_market_data_quality(
        _three_day_bars(),
        context=DataQualityContext(start_date=D1, end_date=D3),
    )

    assert report.status is DataQualityStatus.SKIP
    assert any(issue.code == "calendar_missing" for issue in report.issues)


def test_data_outside_calendar_coverage_skips():
    report = check_market_data_quality(
        [_bar(D1), _bar(D3)],
        context=DataQualityContext(expected_trading_dates=(D1, D2)),
    )

    assert report.status is DataQualityStatus.SKIP
    assert any(
        issue.code == "calendar_coverage_exceeded" for issue in report.issues
    )


def test_empty_calendar_skips():
    report = check_market_data_quality(
        [_bar(D1), _bar(D2)],
        context=DataQualityContext(expected_trading_dates=()),
    )

    assert report.status is DataQualityStatus.SKIP
    assert any(issue.code == "calendar_empty" for issue in report.issues)


def test_fail_dominates_warn_and_skip():
    report = check_market_data_quality(
        [],
        context=DataQualityContext(start_date=D1, end_date=D3),
    )

    assert report.status is DataQualityStatus.FAIL


def test_dataframe_input_is_supported():
    frame = pd.DataFrame(_three_day_bars())

    report = check_market_data_quality(frame)

    assert report.status is DataQualityStatus.PASS
    assert report.checked_rows == 3


def test_chinese_column_aliases_are_supported():
    bars = [
        {
            "日期": "2026-01-05",
            "开盘": 10.0,
            "最高": 10.5,
            "最低": 9.5,
            "收盘": 10.2,
            "成交量": 1000,
        },
        {
            "日期": "2026-01-06",
            "开盘": 10.2,
            "最高": 10.8,
            "最低": 9.9,
            "收盘": 10.6,
            "成交量": 1200,
        },
    ]

    report = check_market_data_quality(bars)

    assert report.status is DataQualityStatus.PASS


def test_custom_check_list_replaces_default_checks():
    def always_warn(bars, context):
        return [
            DataQualityIssue(
                code="custom_warning",
                status=DataQualityStatus.WARN,
                message="自定义检查告警",
            )
        ]

    report = check_market_data_quality(
        _three_day_bars(),
        checks=(always_warn,),
    )

    assert report.status is DataQualityStatus.WARN
    assert [issue.code for issue in report.issues] == ["custom_warning"]


def test_custom_check_can_be_appended_without_changing_others():
    def always_skip(bars, context):
        return [
            DataQualityIssue(
                code="custom_skip",
                status=DataQualityStatus.SKIP,
                message="自定义检查无法验证",
            )
        ]

    report = check_market_data_quality(
        _three_day_bars(),
        context=DataQualityContext(),
        checks=DEFAULT_CHECKS + (always_skip,),
    )

    assert report.status is DataQualityStatus.SKIP
    assert any(issue.code == "custom_skip" for issue in report.issues)


def test_broken_check_does_not_block_other_checks():
    def broken_check(bars, context):
        raise RuntimeError("boom")

    report = check_market_data_quality(
        _three_day_bars(),
        checks=(broken_check,),
    )

    assert report.status is DataQualityStatus.SKIP
    assert any(
        issue.code == "check_exception:broken_check" for issue in report.issues
    )
