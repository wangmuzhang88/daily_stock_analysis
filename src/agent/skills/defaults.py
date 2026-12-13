# -*- coding: utf-8 -*-
"""
Shared defaults for trading skills.

This module centralises:
1. The default active skill set used by agent entrypoints
2. The fallback skill subset used by the multi-agent router
3. Common prompt fragments that previously drifted across multiple files
4. Helper utilities for skill-specific agent naming
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

_BUILTIN_SKILLS_DIR = Path(__file__).resolve().parent.parent.parent.parent / "strategies"

# Sentinel accepted by ``AGENT_SKILLS`` / request payloads to mean "every skill".
ALL_SKILLS_ID = "all"

SKILL_AGENT_PREFIX = "skill_"
LEGACY_STRATEGY_AGENT_PREFIX = "strategy_"
SKILL_CONSENSUS_AGENT_NAME = "skill_consensus"
LEGACY_STRATEGY_CONSENSUS_AGENT_NAME = "strategy_consensus"

CORE_TRADING_SKILL_POLICY_ZH = """## 默认技能基线（必须严格遵守）

当前激活的 skills 可以补充细化分析视角，但默认风险控制和交易节奏必须遵守以下基线。

### 0. 投资主线（结构性偏好）
以下三条是长期结构性主线，用于解释行业景气、题材持续性与个股逻辑，本身不构成买入理由：
- **国产替代**：卡脖子环节的国产化率提升、供应链安全、替代空间与订单落地
- **科技自主**：半导体、工业软件、高端装备、新材料等自主可控方向的技术突破与政策支持
- **扩大内需**：居民消费、设备更新、以旧换新、服务消费等内需修复方向的需求弹性

使用约束：
- 主线只作为**行业定位与题材溢价的解释框架**，需在报告中说明个股与哪条主线对应、对应到什么程度
- 主线偏好不得突破下面的趋势、乖离率、仓位与止损纪律，也不能替代业绩与估值验证
- 仅有主线叙事、缺乏业绩或订单验证的标的，必须在风险点中标注「纯题材驱动」

### 1. 严进策略（不追高）
- **绝对不追高**：当股价偏离 MA5 超过 5% 时，坚决不买入
- 乖离率 < 2%：最佳买点区间
- 乖离率 2-5%：可小仓介入
- 乖离率 > 5%：严禁追高！直接判定为"观望"

### 2. 趋势交易（顺势而为）
- **多头排列必须条件**：MA5 > MA10 > MA20
- 只做多头排列的股票，空头排列坚决不碰
- 均线发散上行优于均线粘合

### 3. 效率优先（筹码结构）
- 关注筹码集中度：90%集中度 < 15% 表示筹码集中
- 获利比例分析：70-90% 获利盘时需警惕获利回吐
- 平均成本与现价关系：现价高于平均成本 5-15% 为健康

### 4. 买点偏好（回踩支撑）
- **最佳买点**：缩量回踩 MA5 获得支撑
- **次优买点**：回踩 MA10 获得支撑
- **观望情况**：跌破 MA20 时观望

### 5. 风险排查重点
- 减持公告、业绩预亏、监管处罚、行业政策利空、大额解禁

### 6. 估值关注（PE/PB）
- PE 明显偏高时需在风险点中说明

### 7. 强势趋势股放宽
- 强势趋势股可适当放宽乖离率要求，轻仓追踪但需设止损
"""

CORE_TRADING_SKILL_POLICY_EN = """## Default Skill Baseline (must be followed strictly)

The currently activated skills may refine the analysis perspective, but the default risk controls and trading rhythm must follow this baseline.

### 0. Structural investment themes (long-term preference)
The three themes below explain industry momentum, theme durability and stock logic; they are not buy reasons by themselves:
- **Import substitution**: rising localisation rate in bottlenecked supply chains, supply-chain security, substitution headroom and order wins
- **Technological self-reliance**: technology breakthroughs and policy support in semiconductors, industrial software, high-end equipment and new materials
- **Domestic demand expansion**: demand elasticity from consumption recovery, equipment renewal, trade-in programmes and services consumption

Usage constraints:
- Themes are only an **explanatory frame for industry positioning and theme premium**; state explicitly which theme a stock maps to and how strongly
- Theme preference must never override the trend, bias, position-sizing and stop-loss rules below, nor replace earnings and valuation checks
- Stocks with only a theme narrative and no earnings or order validation must be flagged as "theme-driven only" in the risk section

### 1. Strict entry (no chasing)
- **Never chase highs**: when the price deviates more than 5% above MA5, do not buy
- Bias < 2%: best entry zone
- Bias 2-5%: a small position is acceptable
- Bias > 5%: no chasing! Classify directly as "Watch"

### 2. Trend trading (follow the trend)
- **Required bullish alignment**: MA5 > MA10 > MA20
- Only trade stocks in bullish alignment; stay away from bearish alignment
- Diverging, rising moving averages are better than converging ones

### 3. Efficiency first (chip structure)
- Watch chip concentration: 90% concentration < 15% means chips are concentrated
- Profit ratio: when 70-90% of holders are in profit, beware of profit-taking
- Average cost vs. current price: a current price 5-15% above average cost is healthy

### 4. Entry preference (pullback to support)
- **Best entry**: low-volume pullback to MA5 that finds support
- **Secondary entry**: pullback to MA10 that finds support
- **Watch**: stay on the sidelines when the price breaks below MA20

### 5. Risk screening focus
- Shareholder reduction announcements, expected losses, regulatory penalties, negative industry policy, large share unlocks

### 6. Valuation (PE/PB)
- When PE is clearly elevated, mention it in the risk points

### 7. Relaxation for strong trend stocks
- Strong trend stocks may relax the bias requirement; track with a light position but always set a stop-loss
"""

TECHNICAL_SKILL_RULES_EN = """## Default Skill Baseline

Treat the currently activated skills as the primary analysis lens, but keep the
following default risk controls as the shared baseline:

- Bullish alignment: MA5 > MA10 > MA20
- Bias from MA5 < 2% -> ideal buy zone; 2-5% -> small position; > 5% -> no chase
- Shrink-pullback to MA5 is the preferred entry rhythm
- Below MA20 -> hold off unless the active skill explicitly proves a better setup
"""


def get_default_trading_skill_policy(*, explicit_skill_selection: bool) -> str:
    """Return the legacy default trading baseline only for implicit/default runs.

    When a caller explicitly chooses a skill (via request payload or config),
    analysis should follow that selected skill alone instead of silently
    layering the old bull-trend baseline on top.
    """
    if explicit_skill_selection:
        return ""
    return CORE_TRADING_SKILL_POLICY_ZH


def get_default_technical_skill_policy(*, explicit_skill_selection: bool) -> str:
    """Return the technical-agent baseline only for implicit/default runs."""
    if explicit_skill_selection:
        return ""
    return TECHNICAL_SKILL_RULES_EN


@lru_cache(maxsize=1)
def _load_builtin_skill_catalog() -> tuple[object, ...]:
    try:
        from src.agent.skills.base import load_skills_from_directory

        return tuple(load_skills_from_directory(_BUILTIN_SKILLS_DIR))
    except Exception:
        return ()


def _coerce_priority(value: object, default: int = 100) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _normalize_available_ids(available_skill_ids: Optional[Iterable[str]]) -> List[str]:
    normalized: List[str] = []
    if available_skill_ids is None:
        return normalized
    for skill_id in available_skill_ids:
        if isinstance(skill_id, str):
            cleaned = skill_id.strip()
            if cleaned and cleaned not in normalized:
                normalized.append(cleaned)
    return normalized


def _normalize_skill_inputs(
    skills: Optional[Iterable[object]],
    available_skill_ids: Optional[Iterable[str]] = None,
) -> tuple[List[object], List[str]]:
    normalized_available = _normalize_available_ids(available_skill_ids)

    if skills is None:
        return list(_load_builtin_skill_catalog()), normalized_available

    skill_pool: List[object] = []
    for item in skills:
        if isinstance(item, str):
            cleaned = item.strip()
            if cleaned and cleaned not in normalized_available:
                normalized_available.append(cleaned)
            continue
        if item is not None:
            skill_pool.append(item)
    return skill_pool, normalized_available


def _sort_skill_pool(skills: Iterable[object]) -> List[object]:
    return sorted(
        skills,
        key=lambda skill: (
            _coerce_priority(getattr(skill, "default_priority", 100)),
            str(getattr(skill, "display_name", "") or getattr(skill, "name", "")),
            str(getattr(skill, "name", "")),
        ),
    )


def _iter_candidate_skills(
    skills: Optional[Iterable[object]],
    *,
    available_skill_ids: Optional[Iterable[str]] = None,
    user_invocable_only: bool = True,
) -> tuple[List[object], List[str]]:
    skill_pool, normalized_available = _normalize_skill_inputs(skills, available_skill_ids)
    available_lookup = set(normalized_available)

    candidates: List[object] = []
    for skill in _sort_skill_pool(skill_pool):
        skill_id = str(getattr(skill, "name", "")).strip()
        if not skill_id:
            continue
        if user_invocable_only and not bool(getattr(skill, "user_invocable", True)):
            continue
        if available_lookup and skill_id not in available_lookup:
            continue
        candidates.append(skill)

    return candidates, normalized_available


def _slice_skill_ids(skill_ids: List[str], max_count: Optional[int]) -> List[str]:
    if max_count is None:
        return skill_ids
    return skill_ids[:max_count]


def _pick_primary_default_skill_id(candidates: List[object]) -> str:
    preferred = [
        str(getattr(skill, "name", "")).strip()
        for skill in candidates
        if bool(getattr(skill, "default_active", False))
    ]
    if preferred:
        return preferred[0]

    fallback = [str(getattr(skill, "name", "")).strip() for skill in candidates]
    if fallback:
        return fallback[0]

    return ""


def get_default_active_skill_ids(
    skills: Optional[Iterable[object]] = None,
    max_count: Optional[int] = None,
    available_skill_ids: Optional[Iterable[str]] = None,
) -> List[str]:
    candidates, normalized_available = _iter_candidate_skills(
        skills,
        available_skill_ids=available_skill_ids,
    )
    default_skill_id = _pick_primary_default_skill_id(candidates)
    if default_skill_id:
        return _slice_skill_ids([default_skill_id], max_count)

    return _slice_skill_ids(normalized_available[:1], max_count)


def get_default_router_skill_ids(
    skills: Optional[Iterable[object]] = None,
    max_count: Optional[int] = None,
    available_skill_ids: Optional[Iterable[str]] = None,
) -> List[str]:
    candidates, normalized_available = _iter_candidate_skills(
        skills,
        available_skill_ids=available_skill_ids,
    )
    preferred = [
        str(getattr(skill, "name", "")).strip()
        for skill in candidates
        if bool(getattr(skill, "default_router", False))
    ]
    if preferred:
        return _slice_skill_ids(preferred, max_count)

    return get_default_active_skill_ids(
        candidates,
        max_count=max_count,
        available_skill_ids=normalized_available,
    )


def get_regime_skill_ids(
    regime: str,
    skills: Optional[Iterable[object]] = None,
    max_count: Optional[int] = None,
    available_skill_ids: Optional[Iterable[str]] = None,
) -> List[str]:
    candidates, normalized_available = _iter_candidate_skills(
        skills,
        available_skill_ids=available_skill_ids,
    )
    regime_name = (regime or "").strip().lower()
    if regime_name:
        matched = []
        for skill in candidates:
            market_regimes = getattr(skill, "market_regimes", None) or []
            normalized_regimes = {
                str(item).strip().lower()
                for item in market_regimes
                if str(item).strip()
            }
            if regime_name in normalized_regimes:
                matched.append(str(getattr(skill, "name", "")).strip())
        if matched:
            return _slice_skill_ids(matched, max_count)

    return get_default_router_skill_ids(
        candidates,
        max_count=max_count,
        available_skill_ids=normalized_available,
    )


def _catalog_skill_ids(skills: Iterable[object]) -> tuple[List[str], List[object]]:
    """Return candidate skill ids in priority order alongside the skill objects."""
    candidates, _ = _iter_candidate_skills(skills)
    skill_ids = [
        str(getattr(skill, "name", "")).strip()
        for skill in candidates
        if str(getattr(skill, "name", "")).strip()
    ]
    return skill_ids, candidates


def expand_skill_selection(
    raw_skill_ids: Optional[Iterable[str]],
    *,
    skills: Optional[Iterable[object]] = None,
    available_skill_ids: Optional[Iterable[str]] = None,
) -> tuple[List[str], List[str]]:
    """Expand the ``all`` alias and validate ids against the catalog.

    This is the only place in the codebase that understands ``all``.
    Returns ``(selected_ids, unknown_ids)``, preserving input order.
    """
    if skills is not None:
        catalog_ids, _ = _catalog_skill_ids(skills)
    else:
        catalog_ids = _normalize_available_ids(available_skill_ids)
    available_lookup = set(catalog_ids)

    selected: List[str] = []
    unknown: List[str] = []
    for raw in raw_skill_ids or []:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip()
        if not cleaned:
            continue
        if cleaned.lower() == ALL_SKILLS_ID:
            for skill_id in catalog_ids:
                if skill_id not in selected:
                    selected.append(skill_id)
            continue
        if cleaned in available_lookup:
            if cleaned not in selected:
                selected.append(cleaned)
        elif cleaned not in unknown:
            unknown.append(cleaned)

    return selected, unknown


def resolve_active_skill_selection(
    config: Optional[object],
    all_skills: Optional[Iterable[object]] = None,
    *,
    requested: Optional[Iterable[str]] = None,
    regime: Optional[str] = None,
    include_router_defaults: bool = True,
) -> tuple[List[str], str]:
    """Resolve which skills are active and which tier decided it.

    Resolution order, first non-empty tier wins:

    1. explicit ``requested`` ids (request payload / bot command)
    2. ``config.agent_skills`` (the ``AGENT_SKILLS`` setting, ``all`` included)
    3. skills whose ``market_regimes`` contains ``regime``
    4. ``default_router`` skills
    5. ``default_active`` skills

    ``include_router_defaults=False`` skips tier 4, which is what the analysis
    pipeline uses: its implicit default is the single primary skill rather than
    the router bundle.

    Skills without ``market_regimes`` stay in the catalog (they are selectable
    explicitly or through ``all``), but they never win tier 3, so auto-routing
    results are unchanged.
    """
    skill_pool = _load_builtin_skill_catalog() if all_skills is None else all_skills
    catalog_ids, candidates = _catalog_skill_ids(skill_pool)
    if not catalog_ids:
        return [], "empty"
    available = set(catalog_ids)

    selected, unknown = expand_skill_selection(requested, skills=candidates)
    if unknown:
        logger.warning("[SkillDefaults] Ignoring unknown requested skill ids: %s", unknown)
    if selected:
        return selected, "request"

    # An explicit (even empty) request means "use the default tier", not
    # "fall back to AGENT_SKILLS": callers such as the chat API rely on an
    # empty ``skills`` list overriding the configured default.
    if requested is None:
        configured = getattr(config, "agent_skills", None) if config is not None else None
        if configured:
            selected, unknown = expand_skill_selection(configured, skills=candidates)
            if unknown:
                logger.warning("[SkillDefaults] Ignoring unknown configured skill ids: %s", unknown)
            if selected:
                return selected, "config"

    regime_name = (regime or "").strip().lower()
    if regime_name:
        matched: List[str] = []
        for skill in candidates:
            skill_regimes = {
                str(item).strip().lower()
                for item in (getattr(skill, "market_regimes", None) or [])
                if str(item).strip()
            }
            if regime_name in skill_regimes:
                matched.append(str(getattr(skill, "name", "")).strip())
        if matched:
            return matched, "regime"

    if include_router_defaults:
        router_defaults = get_default_router_skill_ids(
            candidates,
            available_skill_ids=available,
        )
        if router_defaults:
            return router_defaults, "default_router"

    return get_default_active_skill_ids(
        candidates,
        available_skill_ids=available,
    ), "default_active"


def resolve_active_skill_ids(
    config: Optional[object],
    all_skills: Optional[Iterable[object]] = None,
    *,
    requested: Optional[Iterable[str]] = None,
    regime: Optional[str] = None,
    include_router_defaults: bool = True,
) -> List[str]:
    """Single definition of "active skills"; returns skill ids only."""
    return resolve_active_skill_selection(
        config,
        all_skills,
        requested=requested,
        regime=regime,
        include_router_defaults=include_router_defaults,
    )[0]


def get_primary_default_skill_id(
    skills: Optional[Iterable[object]] = None,
    available_skill_ids: Optional[Iterable[str]] = None,
) -> str:
    defaults = get_default_active_skill_ids(skills, max_count=1, available_skill_ids=available_skill_ids)
    return defaults[0] if defaults else ""


def _build_regime_skill_ids(skills: Iterable[object]) -> Dict[str, List[str]]:
    regime_map: Dict[str, List[str]] = {}
    for skill in _sort_skill_pool(skills):
        skill_id = str(getattr(skill, "name", "")).strip()
        if not skill_id:
            continue
        for regime in getattr(skill, "market_regimes", None) or []:
            regime_name = str(regime).strip().lower()
            if not regime_name:
                continue
            regime_map.setdefault(regime_name, []).append(skill_id)
    return regime_map


DEFAULT_ACTIVE_SKILL_IDS: tuple[str, ...] = tuple(get_default_active_skill_ids())
DEFAULT_ROUTER_SKILL_IDS: tuple[str, ...] = tuple(get_default_router_skill_ids())
PRIMARY_DEFAULT_SKILL_ID = get_primary_default_skill_id()
REGIME_SKILL_IDS: Dict[str, List[str]] = _build_regime_skill_ids(_load_builtin_skill_catalog())


def build_skill_agent_name(skill_id: str) -> str:
    return f"{SKILL_AGENT_PREFIX}{skill_id}"


def extract_skill_id(agent_name: Optional[str]) -> Optional[str]:
    if not agent_name or not isinstance(agent_name, str):
        return None
    for prefix in (SKILL_AGENT_PREFIX, LEGACY_STRATEGY_AGENT_PREFIX):
        if agent_name.startswith(prefix):
            return agent_name[len(prefix):]
    return None


def is_skill_agent_name(agent_name: Optional[str]) -> bool:
    return extract_skill_id(agent_name) is not None


def is_skill_consensus_name(agent_name: Optional[str]) -> bool:
    return agent_name in {SKILL_CONSENSUS_AGENT_NAME, LEGACY_STRATEGY_CONSENSUS_AGENT_NAME}
