# -*- coding: utf-8 -*-
"""政策催化赛道清单的匹配与渲染。

这份清单是人工维护的题材映射，用来在分析提示词里标注「个股属于哪条政策赛道」。
这里锁定四件事：
1. 代码命中优先，且能兼容带前缀的代码写法；
2. 名称关键词命中可作为补充；
3. 未命中、配置缺失或配置损坏时 fail-open 返回 None，不影响分析主流程；
4. 渲染结果带等级标签与「不构成买入依据」的免责约束。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.services.policy_theme_context import (
    build_policy_theme_summary,
    match_themes,
)


THEMES_YAML = """
version: 1
updated_at: "2026-12-10"
themes:
  - id: robotics
    name: 机器人
    name_en: Robotics
    level: national
    catalyst: 国资委第四批创新联合体（2026-12）
    chain: 部件 + 整机 + 场景
    codes: ["605488"]
    keywords: [电子皮肤, 灵巧手]
  - id: quantum
    name: 量子科技
    name_en: Quantum technology
    level: national
    catalyst: 国资委第四批创新联合体（2026-12）
    chain: 量子通信 + 量子计算
    codes: []
    keywords: [量子]
"""


class PolicyThemeContextTest(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.config_path = Path(self._tmpdir.name) / "policy_themes.yaml"
        self.config_path.write_text(THEMES_YAML, encoding="utf-8")

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_code_match_returns_theme(self):
        summary = build_policy_theme_summary(
            "605488", report_language="zh", config_path=self.config_path
        )
        self.assertIsNotNone(summary)
        self.assertIn("政策催化", summary)
        self.assertIn("**机器人**（国家级）", summary)
        self.assertIn("国资委第四批创新联合体", summary)
        self.assertIn("部件 + 整机 + 场景", summary)
        self.assertIn("不构成买入依据", summary)

    def test_code_match_accepts_prefixed_code(self):
        prefixed = build_policy_theme_summary(
            "sh605488", report_language="zh", config_path=self.config_path
        )
        self.assertIsNotNone(prefixed)
        self.assertIn("机器人", prefixed)

    def test_name_keyword_match(self):
        themes = match_themes(
            "000001", stock_name="某某电子皮肤材料", config_path=self.config_path
        )
        self.assertEqual([theme["id"] for theme in themes], ["robotics"])

    def test_unmatched_stock_returns_none(self):
        self.assertIsNone(
            build_policy_theme_summary(
                "000002", stock_name="万科A", report_language="zh", config_path=self.config_path
            )
        )

    def test_english_rendering_uses_english_labels(self):
        summary = build_policy_theme_summary(
            "605488", report_language="en", config_path=self.config_path
        )
        self.assertIsNotNone(summary)
        self.assertIn("Policy Catalysts", summary)
        self.assertIn("**Robotics** (National)", summary)
        self.assertIn("Theme attribution only", summary)

    def test_missing_or_broken_config_fails_open(self):
        missing = Path(self._tmpdir.name) / "not_exists.yaml"
        self.assertIsNone(
            build_policy_theme_summary("605488", report_language="zh", config_path=missing)
        )

        broken = Path(self._tmpdir.name) / "broken.yaml"
        broken.write_text("themes: [", encoding="utf-8")
        self.assertIsNone(
            build_policy_theme_summary("605488", report_language="zh", config_path=broken)
        )


class RepositoryThemeConfigTest(unittest.TestCase):
    """仓库自带的清单至少必须能解析，且 605488 仍映射到机器人赛道。"""

    def test_shipped_config_is_parseable_and_matches_known_stock(self):
        summary = build_policy_theme_summary("605488", stock_name="福莱新材", report_language="zh")
        self.assertIsNotNone(summary)
        self.assertIn("机器人", summary)


if __name__ == "__main__":
    unittest.main()
