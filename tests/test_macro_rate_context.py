# -*- coding: utf-8 -*-
"""A股大盘复盘「外部环境」事实行的测试。"""

from datetime import date
from unittest.mock import MagicMock, patch

from src.services import macro_rate_context as mrc


def _fake_result(records):
    result = MagicMock()
    result.records.return_value = records
    return result


def _snapshot(**overrides):
    payload = {
        "rate_pct": 4.25,
        "as_of": "2026-12-04",
        "change_bp": -25.0,
        "previous_rate_pct": 4.5,
        "source": "FXMacroData",
        "fetched_at": "2026-12-07 10:00",
    }
    payload.update(overrides)
    return mrc.PolicyRateSnapshot(**payload)


def test_extract_observations_parses_iso_dates_and_nested_records():
    records = [
        {"date": "2026-12-04", "value": 4.25},
        {"record": {"observed_at": "2026-11-05T00:00:00Z", "policy_rate": 4.5}},
        {"date": "not-a-date", "value": 4.0},
        {"date": "2026-12-04", "value": None},
    ]

    assert mrc._extract_observations(records) == [
        ("2026-12-04", 4.25),
        ("2026-11-05", 4.5),
    ]


def test_fetch_parses_latest_observation_and_change():
    with patch("fxmacrodata_public.FXMacroDataClient") as client_cls:
        client_cls.return_value.execute.return_value = _fake_result(
            [
                {"date": "2026-12-04", "value": 4.25},
                {"date": "2026-11-05", "value": 4.5},
            ]
        )

        snapshot = mrc._fetch_policy_rate()

    assert snapshot is not None
    assert snapshot.rate_pct == 4.25
    assert snapshot.as_of == "2026-12-04"
    assert snapshot.change_bp == -25.0


def test_fetch_returns_none_when_client_raises():
    with patch("fxmacrodata_public.FXMacroDataClient") as client_cls:
        client_cls.return_value.execute.side_effect = RuntimeError("request timeout")

        assert mrc._fetch_policy_rate() is None


def test_get_policy_rate_snapshot_caches_per_day():
    mrc.reset_policy_rate_cache()
    snapshot = _snapshot()
    try:
        with patch.object(mrc, "_fetch_policy_rate", return_value=snapshot) as fetch:
            assert mrc.get_policy_rate_snapshot(today=date(2026, 12, 7)) is snapshot
            assert mrc.get_policy_rate_snapshot(today=date(2026, 12, 7)) is snapshot

        assert fetch.call_count == 1
    finally:
        mrc.reset_policy_rate_cache()


def test_render_marks_unavailable_without_calling_direction():
    line = mrc.render_cn_market_review_external_line(None)

    assert "数据暂不可用" in line
    assert "不作为" not in line


def test_render_includes_rate_date_and_change():
    line = mrc.render_cn_market_review_external_line(_snapshot())

    assert "4.25%" in line
    assert "2026-12-04" in line
    assert "-25.0bp" in line
    assert "不作为 A 股方向判断依据" in line


def test_cn_market_review_uses_service_snapshot(monkeypatch):
    from src.market_analyzer import MarketAnalyzer

    monkeypatch.setattr(mrc, "get_policy_rate_snapshot", lambda **_: None)

    block = MarketAnalyzer(region="cn")._build_external_env_block()

    assert "数据暂不可用" in block


def test_external_env_block_only_applies_to_a_share():
    from src.market_analyzer import MarketAnalyzer

    assert MarketAnalyzer(region="us")._build_external_env_block() == ""
    assert MarketAnalyzer(region="hk")._build_external_env_block() == ""


def test_inject_places_external_line_in_market_summary_section():
    from src.market_analyzer import MarketAnalyzer, MarketOverview

    analyzer = MarketAnalyzer(region="cn")
    external_line = "- **外部环境**：美联储政策利率 4.25%（截至 2026-12-04，FXMacroData）。"
    review = "### 一、盘面总览\n正文。\n\n### 二、指数结构\n指数。\n"

    result = analyzer._inject_data_into_review(
        review,
        MarketOverview(date="2026-12-07"),
        external_line=external_line,
    )

    assert external_line in result
    assert result.index(external_line) < result.index("### 二、指数结构")


def test_template_review_renders_external_line():
    from src.market_analyzer import MarketAnalyzer, MarketOverview

    analyzer = MarketAnalyzer(region="cn")
    external_line = "- **外部环境**：美联储政策利率 4.25%（截至 2026-12-04）。"

    report = analyzer._generate_template_review(
        MarketOverview(date="2026-12-07"),
        [],
        external_line=external_line,
    )

    assert external_line in report
