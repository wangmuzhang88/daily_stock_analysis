# -*- coding: utf-8 -*-
"""新闻时效守卫：禁止把历史新闻外推成当日催化。

背景：复盘报告曾把 12-08 的新闻当作 12-10 的催化，模型自己在风险提示里
承认「近三日新闻主要描述 12 月 8 日盘面」。根因是 prompt 虽带了发布时间，
但没有约束模型区分「历史信息」与「今日新增催化」。

这里锁定三件事：
1. 中文 prompt 出现时效约束，并写明复盘日期；
2. 英文 prompt 使用英文约束文案；
3. 缺少发布时间的新闻会被显式标注，避免模型默认它是最新的。
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.market_analyzer import MarketAnalyzer, MarketIndex, MarketOverview
from src.search_service import SearchResult


def _overview(date_text="2026-12-10"):
    return MarketOverview(
        date=date_text,
        indices=[MarketIndex(code="000001", name="上证指数", current=3600.0, change_pct=0.5)],
    )


class NewsFreshnessGuardTest(unittest.TestCase):
    def test_chinese_guard_mentions_review_date_and_ban(self):
        guard = MarketAnalyzer._news_freshness_guard("2026-12-10", "zh")
        self.assertIn("时效约束", guard)
        self.assertIn("2026-12-10", guard)
        self.assertIn("不得当作今日新增催化", guard)
        self.assertIn("发布时间未知", guard)

    def test_english_guard_uses_english_wording(self):
        guard = MarketAnalyzer._news_freshness_guard("2026-12-10", "en")
        self.assertIn("Freshness rule", guard)
        self.assertIn("2026-12-10", guard)
        self.assertIn("never present them as today's catalyst", guard)

    def test_missing_date_falls_back_to_generic_anchor(self):
        guard = MarketAnalyzer._news_freshness_guard("", "zh")
        self.assertIn("复盘日", guard)
        self.assertNotIn("（）", guard)


class ReviewPromptNewsFreshnessTest(unittest.TestCase):
    def setUp(self):
        self.analyzer = MarketAnalyzer(search_service=None, analyzer=None, region="cn")

    def test_prompt_marks_undated_news_and_carries_guard(self):
        news = [
            SearchResult(
                title="旧新闻：12月8日盘面回顾",
                snippet="描述 12 月 8 日的盘面情况",
                url="",
                source="测试源",
                published_date="2026-12-08",
            ),
            SearchResult(
                title="无日期新闻",
                snippet="没有发布时间的条目",
                url="",
                source="测试源",
            ),
        ]

        lang = self.analyzer._get_review_language()
        prompt = self.analyzer._build_review_prompt(_overview(), news)

        self.assertIn("2026-12-08", prompt)
        self.assertIn("date unknown" if lang == "en" else "日期未知", prompt)
        self.assertIn(MarketAnalyzer._news_freshness_guard("2026-12-10", lang), prompt)


if __name__ == "__main__":
    unittest.main()
