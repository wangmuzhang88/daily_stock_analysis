# -*- coding: utf-8 -*-
"""单股/日报必须给出因子覆盖度，明确哪些因子域可用、哪些降级。

背景：报告此前只呈现「有数据的部分」，筹码缺失、资金流接口不支持、
新闻零命中都会静默消失，读报告的人无法判断结论建立在哪些因子上。
这里把 AnalysisContextPack 的公开概览渲染成一张覆盖度表，
锁定四件事：
1. 中文报告出现「因子覆盖度」与数据完整度；
2. 英文报告使用英文表头与状态；
3. 状态未收录或概览缺失时不渲染任何内容（不产出空表）；
4. 单股报告链路里确实带上了这张表。
"""

import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.analyzer import AnalysisResult
from src.notification import NotificationService


def _overview():
    return {
        "blocks": [
            {"key": "quote", "label": "行情", "status": "available", "source": "akshare"},
            {
                "key": "technical",
                "label": "技术指标",
                "status": "partial",
                "warnings": ["intraday_realtime_overlay"],
            },
            {
                "key": "chip",
                "label": "筹码",
                "status": "missing",
                "missing_reasons": ["chip_distribution_missing"],
            },
            {
                "key": "fundamentals",
                "label": "基本面",
                "status": "not_supported",
                "missing_reasons": ["fundamental_not_supported"],
            },
        ],
        "data_quality": {"overall_score": 82, "level": "usable"},
    }


def _make_result(overview=None, report_language="zh"):
    result = AnalysisResult(
        code="600519",
        name="测试标的",
        sentiment_score=50,
        trend_prediction="震荡",
        operation_advice="观望",
        analysis_summary="用于测试的综合分析。",
        report_language=report_language,
        success=True,
    )
    if overview is not None:
        result.analysis_context_pack_overview = overview
    return result


class FactorCoverageBlockTest(unittest.TestCase):
    def setUp(self):
        self.service = NotificationService.__new__(NotificationService)
        self.service._config = SimpleNamespace(report_show_llm_model=False)
        self.service._report_show_llm_model = False

    def test_chinese_section_lists_every_block_status(self):
        lines = []
        self.service._append_factor_coverage(lines, _make_result(_overview()), "zh")
        text = "\n".join(lines)

        self.assertIn("### 🧩 因子覆盖度", text)
        self.assertIn("**数据完整度**: 82 / 100 · 可用", text)
        self.assertIn("| 行情 | ✅ 可用 |", text)
        self.assertIn("| 技术指标 | ⚠️ 部分 | intraday_realtime_overlay |", text)
        self.assertIn("| 筹码 | ❌ 缺失 | chip_distribution_missing |", text)
        self.assertIn("| 基本面 | 🚫 不支持 | fundamental_not_supported |", text)

    def test_english_section_uses_english_labels(self):
        lines = []
        self.service._append_factor_coverage(lines, _make_result(_overview()), "en")
        text = "\n".join(lines)

        self.assertIn("### 🧩 Factor Coverage", text)
        self.assertIn("Data completeness", text)
        self.assertIn("✅ Available", text)
        self.assertIn("🚫 Not supported", text)

    def test_missing_or_empty_overview_renders_nothing(self):
        for overview in (None, {}, {"blocks": []}, {"blocks": "broken"}):
            lines = []
            self.service._append_factor_coverage(lines, _make_result(overview), "zh")
            self.assertEqual(lines, [], f"overview={overview!r} 不应产出内容")

    def test_unknown_status_is_skipped_without_breaking_table(self):
        overview = {
            "blocks": [
                {"key": "quote", "label": "行情", "status": "available", "source": "akshare"},
                {"key": "weird", "label": "未知块", "status": "unexpected_state"},
            ]
        }
        lines = []
        self.service._append_factor_coverage(lines, _make_result(overview), "zh")
        text = "\n".join(lines)

        self.assertIn("| 行情 | ✅ 可用 |", text)
        self.assertNotIn("未知块", text)

    def test_single_stock_report_includes_factor_coverage(self):
        report = self.service.generate_single_stock_report(_make_result(_overview()))
        self.assertIn("### 🧩 因子覆盖度", report)
        self.assertIn("| 筹码 | ❌ 缺失 |", report)


if __name__ == "__main__":
    unittest.main()
