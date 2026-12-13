# -*- coding: utf-8 -*-
"""四维文本分量单测。"""

from datetime import datetime
from types import SimpleNamespace

from src.services.retail_sentiment_service import RetailSentimentService
from src.services.retail_sentiment_text import build_text_component

NOW = datetime(2026, 11, 30, 12, 0)
PUBLISHED = "2026-11-30 09:00"

STANCE_WORDS = {
    "bullish": "买入 突破 利好",
    "bearish": "卖出 跌破 利空",
    "neutral": "观望 震荡",
}


def _news(
    count,
    *,
    source="news",
    stance="bullish",
    retail=True,
    published=PUBLISHED,
    title_prefix="条目",
):
    prefix = "小白 请问 " if retail else "估值 基本面 "
    words = STANCE_WORDS[stance]
    return [
        {
            "title": f"{prefix}{words} {title_prefix}{index}",
            "snippet": "",
            "source": source,
            "published_at": published,
        }
        for index in range(count)
    ]


def test_full_component_contract():
    items = _news(8, stance="bullish") + _news(7, stance="bearish") + _news(5, stance="neutral")
    component = build_text_component(items, main_index=50, now=NOW)

    assert component["status"] == "ok"
    assert component["schema_version"] == "retail-text-v1"
    assert component["sample_size"] == 20
    assert component["coverage"] == 1.0
    assert set(component["dimensions"]) == {
        "retail_ratio",
        "signal_strength",
        "extremity",
        "purity",
    }
    assert component["stance_distribution"] == {"bullish": 8, "bearish": 7, "neutral": 5}
    assert 0 <= component["score"] <= 100


def test_insufficient_sample_skips_score():
    component = build_text_component(_news(5), main_index=50, now=NOW)

    assert component["status"] == "insufficient_sample"
    assert component["score"] is None
    assert component["coverage"] == 0.0
    assert "insufficient_sample" in component["warnings"]


def test_balanced_stance_has_low_extremity():
    items = _news(10, stance="bullish", retail=False) + _news(10, stance="bearish", retail=False)
    component = build_text_component(items, main_index=50, now=NOW)

    assert component["status"] == "ok"
    assert component["dimensions"]["extremity"]["value"] < 5
    assert "signal_strength" not in component["dimensions"]
    assert component["coverage"] == 0.75


def test_single_source_is_capped_and_flagged():
    items = _news(16, source="eastmoney") + _news(4, source="xueqiu", title_prefix="雪球")
    component = build_text_component(items, main_index=50, now=NOW)

    assert component["sample_size"] == 12
    assert "single_source" in component["warnings"]


def test_stale_items_are_dropped():
    stale = _news(12, published="2026-11-25 09:00")
    assert build_text_component(stale, now=NOW) is None


def test_duplicate_titles_are_deduplicated():
    duplicated = _news(1) * 10
    component = build_text_component(duplicated, main_index=50, now=NOW)

    assert component["sample_size"] == 1
    assert component["status"] == "insufficient_sample"


def test_counter_keywords_disable_retail_signal():
    items = _news(8, retail=False)
    component = build_text_component(items, main_index=50, now=NOW)

    assert component["status"] == "ok"
    assert component["dimensions"]["retail_ratio"]["value"] == 0
    assert "signal_strength" not in component["dimensions"]


def test_divergence_flag_when_text_differs_from_main_index():
    items = _news(20, stance="bullish")
    component = build_text_component(items, main_index=10, now=NOW)

    assert component["divergence"] is True


def test_service_applies_text_component_weight():
    service = RetailSentimentService(
        config=SimpleNamespace(
            retail_sentiment_enabled=True,
            retail_sentiment_text_enabled=True,
            retail_sentiment_text_weight=0.2,
        )
    )
    snapshot = {
        "index": 60.0,
        "level_code": "greedy",
        "level_label": "乐观",
        "advice_code": "trim_into_strength",
        "advice_label": "情绪偏热，注意兑现节奏，不追高。",
        "extremity_score": 20.0,
        "buy_index": 0.0,
        "sell_index": 20.0,
        "buy_sell_ratio": 0.0,
    }
    items = _news(20, stance="bearish", retail=False)

    merged = service._apply_text_component(snapshot, items)

    assert "text_component" in merged
    assert merged["text_component"]["main_index"] == 60.0
    assert merged["index"] < 60.0
    assert merged["index"] == round(0.8 * 60.0 + 0.2 * merged["text_component"]["score"], 2)


def test_service_keeps_base_index_when_text_disabled():
    service = RetailSentimentService(
        config=SimpleNamespace(retail_sentiment_enabled=True, retail_sentiment_text_enabled=False)
    )
    snapshot = {"index": 60.0}

    assert "text_component" not in service._apply_text_component(snapshot, _news(20))
