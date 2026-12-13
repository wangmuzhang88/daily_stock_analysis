# -*- coding: utf-8 -*-
"""政策催化赛道清单：把人工维护的赛道映射注入分析提示词。

设计约束：
- 只做「题材归属」的事实标注，不产生买卖信号，也不能替代业绩与估值验证；
- 清单位于 ``config/policy_themes.yaml``，由人工维护，读取失败时 fail-open 返回 None；
- 匹配优先级：``codes`` 精确命中 > ``keywords`` 命中（个股名称）。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

try:  # PyYAML 在仓库内已是既有依赖，缺失时降级为不注入
    import yaml
except ImportError:  # pragma: no cover - 环境缺失依赖时的兜底
    yaml = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_MAX_THEMES = 3
_LEVEL_LABELS = {
    "zh": {"national": "国家级", "ministry": "部委级", "local": "地方级"},
    "en": {"national": "National", "ministry": "Ministry", "local": "Local"},
    "ko": {"national": "국가급", "ministry": "부처급", "local": "지방급"},
}
_HEADINGS = {
    "zh": "## 🏛️ 政策催化（人工维护清单）",
    "en": "## 🏛️ Policy Catalysts (manually maintained)",
    "ko": "## 🏛️ 정책 촉매 (수동 관리 목록)",
}
_LABELS = {
    "zh": {"catalyst": "催化", "chain": "环节", "level": "level"},
    "en": {"catalyst": "Catalyst", "chain": "Chain", "level": "level"},
    "ko": {"catalyst": "촉매", "chain": "체인", "level": "level"},
}
_DISCLAIMERS = {
    "zh": "> 仅作题材归属事实，不构成买入依据；缺少业绩或订单验证时必须标注「纯题材驱动」。",
    "en": (
        "> Theme attribution only, not a buy signal; flag as \"theme-driven only\" "
        "when there is no earnings or order validation."
    ),
    "ko": "> 테마 귀속 사실일 뿐 매수 근거가 아닙니다. 실적이나 수주 검증이 없으면 \"테마 중심\"으로 표시해야 합니다.",
}

_CONFIG_CACHE: Dict[str, Any] = {}


def default_config_path() -> Path:
    """Return the repository-level manual theme list path."""
    return Path(__file__).resolve().parents[2] / "config" / "policy_themes.yaml"


def _normalize_language(report_language: str) -> str:
    text = str(report_language or "").strip().lower()
    if text.startswith("zh"):
        return "zh"
    if text.startswith("ko"):
        return "ko"
    return "en"


def _load_themes(config_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Load and cache the manual theme list; any failure yields an empty list."""
    if yaml is None:
        return []
    path = Path(config_path) if config_path is not None else default_config_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return []

    cached = _CONFIG_CACHE.get("themes")
    if (
        cached is not None
        and _CONFIG_CACHE.get("path") == str(path)
        and _CONFIG_CACHE.get("mtime") == mtime
    ):
        return cached

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001 - 人工维护文件可能被改坏
        logger.warning("政策赛道清单读取失败 %s: %s", path, exc)
        return []

    themes = [
        item
        for item in (raw.get("themes") or [])
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    ]
    _CONFIG_CACHE.update({"path": str(path), "mtime": mtime, "themes": themes})
    return themes


def _code_aliases(code: str) -> set:
    text = str(code or "").strip().upper()
    if not text:
        return set()
    aliases = {text}
    digits = "".join(ch for ch in text if ch.isdigit())
    if digits:
        aliases.add(digits)
        if len(digits) > 6:
            aliases.add(digits[-6:])
    return aliases


def match_themes(
    code: str,
    *,
    stock_name: str = "",
    config_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Return the manual themes this stock maps to (at most three)."""
    themes = _load_themes(config_path)
    if not themes:
        return []

    aliases = _code_aliases(code)
    name = str(stock_name or "").strip()
    matched: List[Dict[str, Any]] = []
    for theme in themes:
        codes = {str(item).strip().upper() for item in (theme.get("codes") or [])}
        hit = bool(aliases & codes)
        if not hit and name:
            keywords = [str(item).strip() for item in (theme.get("keywords") or [])]
            hit = any(keyword and keyword in name for keyword in keywords)
        if hit:
            matched.append(theme)
        if len(matched) >= _MAX_THEMES:
            break
    return matched


def build_policy_theme_summary(
    code: str,
    *,
    stock_name: str = "",
    report_language: str = "zh",
    config_path: Optional[Path] = None,
) -> Optional[str]:
    """Render the matched themes as a prompt section; None when nothing matches."""
    themes = match_themes(code, stock_name=stock_name, config_path=config_path)
    if not themes:
        return None

    language = _normalize_language(report_language)
    labels = _LABELS[language]
    level_labels = _LEVEL_LABELS[language]

    lines = [_HEADINGS[language], ""]
    for theme in themes:
        name_key = "name_en" if language == "en" else "name"
        theme_name = str(theme.get(name_key) or theme.get("name") or theme.get("id")).strip()
        level = str(theme.get("level") or "").strip().lower()
        level_text = level_labels.get(level, level or "")
        suffix = f"（{level_text}）" if level_text and language == "zh" else (
            f" ({level_text})" if level_text else ""
        )
        catalyst = str(theme.get("catalyst") or "").strip()
        chain = str(theme.get("chain") or "").strip()
        headline = f"- **{theme_name}**{suffix}"
        if catalyst:
            headline += f"｜{labels['catalyst']}：{catalyst}"
        lines.append(headline)
        if chain:
            lines.append(f"  - {labels['chain']}：{chain}")

    lines.extend(["", _DISCLAIMERS[language]])
    return "\n".join(lines)
