# -*- coding: utf-8 -*-
"""大盘复盘 payload 中板块资金动向（sector_fund_flow）字段的注入契约测试。"""

from types import SimpleNamespace
from unittest.mock import patch

from src.core.market_profile import CN_PROFILE, US_PROFILE
from src.core.market_strategy import get_market_strategy_blueprint
from src.market_analyzer import MarketAnalyzer, MarketIndex, MarketOverview

_SNAPSHOT = {
    "schema_version": "sector-fund-flow-v1",
    "status": "ok",
    "trade_date": "2026-11-27",
    "unit": "亿元",
    "times": ["09:31", "09:32"],
    "series": [{"code": "BK1036", "name": "半导体", "net_inflow": 238.24, "values": [12.35, 238.24]}],
    "ranking": {
        "top": [{"code": "BK1036", "name": "半导体", "net_inflow": 238.24}],
        "bottom": [{"code": "BK0493", "name": "银行Ⅱ", "net_inflow": -35.51}],
    },
}

_MARKET_LIGHT = {"dimensions": {"breadth": {"score": 60, "available": True}}}
_REPORT = "## 2026-11-28 大盘复盘\n\n### 一、盘面总览\n正文"


def _make_analyzer(region="cn", enabled=True):
    analyzer = MarketAnalyzer.__new__(MarketAnalyzer)
    analyzer.config = SimpleNamespace(
        report_language="zh",
        market_review_color_scheme="green_up",
        sector_flow_enabled=enabled,
    )
    analyzer.region = region
    analyzer.profile = CN_PROFILE if region == "cn" else US_PROFILE
    analyzer.strategy = get_market_strategy_blueprint(region)
    analyzer.analyzer = None
    analyzer.search_service = None
    return analyzer


def _overview():
    return MarketOverview(
        date="2026-11-28",
        indices=[MarketIndex(code="000001", name="上证指数", current=3500, change_pct=0.8)],
        up_count=3000,
        down_count=1800,
        flat_count=120,
        limit_up_count=40,
        limit_down_count=5,
        total_amount=9800.0,
    )


def test_payload_includes_sector_fund_flow_for_cn():
    analyzer = _make_analyzer()
    with patch("src.market_analyzer.SectorFlowService") as service_cls:
        service_cls.return_value.build_snapshot.return_value = _SNAPSHOT

        payload = analyzer.build_market_review_payload(
            _overview(), [], _REPORT, market_light_snapshot=_MARKET_LIGHT
        )

    service_cls.assert_called_once_with(config=analyzer.config)
    assert payload["sector_fund_flow"] == _SNAPSHOT
    # 既有契约保持不变
    assert payload["kind"] == "market_review"
    assert payload["region"] == "cn"
    assert payload["markdown_report"] == _REPORT
    assert payload["breadth"]["up_count"] == 3000
    assert payload["sections"]


def test_payload_omits_key_when_snapshot_unavailable():
    analyzer = _make_analyzer()
    with patch("src.market_analyzer.SectorFlowService") as service_cls:
        service_cls.return_value.build_snapshot.return_value = None

        payload = analyzer.build_market_review_payload(
            _overview(), [], _REPORT, market_light_snapshot=_MARKET_LIGHT
        )

    assert "sector_fund_flow" not in payload


def test_non_cn_region_skips_sector_flow_service():
    analyzer = _make_analyzer(region="us")
    with patch("src.market_analyzer.SectorFlowService") as service_cls:
        payload = analyzer.build_market_review_payload(
            MarketOverview(
                date="2026-11-28",
                indices=[MarketIndex(code="SPX", name="S&P 500", current=5200.0, change_pct=0.6)],
            ),
            [],
            "US market review",
            market_light_snapshot=_MARKET_LIGHT,
        )

    service_cls.assert_not_called()
    assert "sector_fund_flow" not in payload
