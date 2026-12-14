# -*- coding: utf-8 -*-
"""
===================================
大盘复盘分析模块
===================================

职责：
1. 获取大盘指数数据（上证、深证、创业板）
2. 搜索市场新闻形成复盘情报
3. 使用大模型生成每日大盘复盘报告
"""

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from inspect import getattr_static
from typing import Optional, Dict, Any, List, Tuple

import pandas as pd

from src.agent.provider_trace import resolved_model_provider_identity
from src.config import get_config
from src.report_language import normalize_report_language
from src.search_service import SearchService
from src.core.market_profile import get_profile, MarketProfile
from src.core.market_strategy import get_market_strategy_blueprint
from src.llm.backend_registry import (
    LOCAL_CLI_GENERATION_BACKEND_IDS,
    LITELLM_BACKEND_ID,
    resolve_generation_backend_id,
    resolve_generation_fallback_backend_id,
)
from src.llm.generation_backend import GenerationError, GenerationResult
from src.schemas.market_light import MARKET_LIGHT_REGIONS, MarketLightSnapshot
from src.services.run_diagnostics import record_llm_run, record_llm_run_started
from src.services.intelligence_service import IntelligenceService
from src.services.retail_sentiment_service import RetailSentimentService
from src.services.sector_flow_service import SectorFlowService
from data_provider.base import DataFetcherManager

logger = logging.getLogger(__name__)

_LEGACY_ANALYZER_BACKEND_ID = "legacy_analyzer"

_ENGLISH_SECTION_PATTERNS = {
    "market_summary": r"###\s*(?:1\.\s*)?Market Summary",
    "index_commentary": r"###\s*(?:2\.\s*)?(?:Index Commentary|Major Indices)",
    "sector_highlights": r"###\s*(?:4\.\s*)?(?:Sector Highlights|Sector/Theme Highlights)",
}

_CHINESE_SECTION_PATTERNS = {
    "market_summary": r"###\s*一、(?:盘面总览|市场总结)",
    "index_commentary": r"###\s*二、(?:指数结构|指数点评|主要指数)",
    "sector_highlights": r"###\s*三、(?:板块主线|热点解读|板块表现)",
    "funds_sentiment": r"###\s*四、(?:资金与情绪|资金动向)",
    "news_catalysts": r"###\s*五、(?:消息催化|后市展望)",
}

# 复盘报告时段：标题后缀、首行时段说明和指数表口径随盘前/盘中/盘后切换。
_REPORT_PHASE_LABELS_ZH = {
    "premarket": "盘前",
    "intraday": "盘中",
    "lunch_break": "午间休市",
    "closing_auction": "临近收盘",
    "postmarket": "盘后",
    "non_trading": "非交易日",
}
_REPORT_PHASE_LABELS_EN = {
    "premarket": "pre-market",
    "intraday": "intraday",
    "lunch_break": "lunch break",
    "closing_auction": "near close",
    "postmarket": "post-market",
    "non_trading": "non-trading day",
}
_PREMARKET_LIKE_PHASES = frozenset({"premarket", "non_trading"})
_INTRADAY_LIKE_PHASES = frozenset({"intraday", "lunch_break", "closing_auction"})


@dataclass
class MarketIndex:
    """大盘指数数据"""
    code: str                    # 指数代码
    name: str                    # 指数名称
    current: float = 0.0         # 当前点位
    change: float = 0.0          # 涨跌点数
    change_pct: float = 0.0      # 涨跌幅(%)
    open: float = 0.0            # 开盘点位
    high: float = 0.0            # 最高点位
    low: float = 0.0             # 最低点位
    prev_close: float = 0.0      # 昨收点位
    volume: float = 0.0          # 成交量（手）
    amount: float = 0.0          # 成交额（元）
    amplitude: float = 0.0       # 振幅(%)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'code': self.code,
            'name': self.name,
            'current': self.current,
            'change': self.change,
            'change_pct': self.change_pct,
            'open': self.open,
            'high': self.high,
            'low': self.low,
            'volume': self.volume,
            'amount': self.amount,
            'amplitude': self.amplitude,
        }


@dataclass
class MarketOverview:
    """市场概览数据"""
    date: str                           # 日期
    indices: List[MarketIndex] = field(default_factory=list)  # 主要指数
    up_count: int = 0                   # 上涨家数
    down_count: int = 0                 # 下跌家数
    flat_count: int = 0                 # 平盘家数
    limit_up_count: int = 0             # 涨停家数
    limit_down_count: int = 0           # 跌停家数
    total_amount: float = 0.0           # 两市成交额（亿元）
    # north_flow: float = 0.0           # 北向资金净流入（亿元）- 已废弃，接口不可用
    
    # 板块涨幅榜
    top_sectors: List[Dict] = field(default_factory=list)     # 涨幅前5板块
    bottom_sectors: List[Dict] = field(default_factory=list)  # 跌幅前5板块
    top_concepts: List[Dict] = field(default_factory=list)    # 涨幅前5概念
    bottom_concepts: List[Dict] = field(default_factory=list) # 跌幅前5概念


@dataclass
class MarketLightReviewResult:
    """Internal market-review parts built from one overview fetch."""

    overview: MarketOverview
    report: str
    market_light_snapshot: Optional[Dict[str, Any]]
    structured_payload: Dict[str, Any] = field(default_factory=dict)


class MarketAnalyzer:
    """
    大盘复盘分析器
    
    功能：
    1. 获取大盘指数实时行情
    2. 获取市场涨跌统计
    3. 获取板块涨跌榜
    4. 搜索市场新闻
    5. 生成大盘复盘报告
    """
    
    def __init__(
        self,
        search_service: Optional[SearchService] = None,
        analyzer=None,
        region: str = "cn",
        config: Optional[Any] = None,
    ):
        """
        初始化大盘分析器

        Args:
            search_service: 搜索服务实例
            analyzer: AI分析器实例（用于调用LLM）
            region: 市场区域 cn=A股 hk=港股 us=美股 jp=日本 kr=韩国
            config: 本次复盘使用的配置；未传时读取全局配置
        """
        self.config = config or get_config()
        self.search_service = search_service
        self.analyzer = analyzer
        self.data_manager = DataFetcherManager()
        self.region = region if region in ("cn", "us", "hk", "jp", "kr") else "cn"
        self.profile: MarketProfile = get_profile(self.region)
        self.strategy = get_market_strategy_blueprint(self.region)
        # 上一交易日基线（由 core.market_review 注入落库口径的历史数值），缺失时不渲染前值对比
        self.previous_baseline: Optional[Dict[str, Any]] = None
        # 市场阶段上下文（由 core.market_review 注入），缺失时按 unknown 回退到原有盘后口径
        self.market_phase_context: Optional[Dict[str, Any]] = None
        self._index_technicals_cache: Optional[Dict[str, Any]] = None

    def _log_context(self) -> str:
        return f"component=market_review region={self.region}"

    @staticmethod
    def _resolve_configured_response_provider(
        configured_model: str,
        response_model: str,
        model_list: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        """Match the actual response model against all deployments of one alias."""
        normalized_configured_model = str(configured_model or "").strip()
        normalized_response_model = str(response_model or "").strip().lower()
        if not normalized_configured_model or not normalized_response_model or not model_list:
            return ""

        for entry in model_list:
            params = entry.get("litellm_params", {}) or {}
            model_name = str(entry.get("model_name") or "").strip()
            if not model_name:
                model_name = str(params.get("model") or "").strip()
            if model_name != normalized_configured_model:
                continue

            deployment_model = str(params.get("model") or "").strip()
            if deployment_model.lower() != normalized_response_model:
                continue

            normalized_deployment_model = deployment_model.lower()
            if normalized_deployment_model.startswith("openai/~") or "openrouter" in normalized_deployment_model:
                return "openrouter"

            _resolved_model, resolved_provider = resolved_model_provider_identity(
                deployment_model,
            )
            if resolved_provider:
                return resolved_provider
        return ""

    def _resolve_recorded_provider(
        self,
        *,
        provider: str,
        model: str,
        backend: str,
        usage_provider: str = "",
        response_model: str = "",
    ) -> str:
        """Resolve LiteLLM router aliases before persisting diagnostics."""
        normalized_backend = str(backend or "").strip().lower()
        normalized_model = str(model or "").strip()
        normalized_usage_provider = str(usage_provider or "").strip()
        normalized_response_model = str(response_model or "").strip()
        normalized_provider = str(provider or "").strip()
        resolved_route_provider = ""
        if normalized_backend == "litellm" and normalized_model:
            resolved_route_model, resolved_route_provider = resolved_model_provider_identity(
                normalized_model,
                getattr(self.config, "llm_model_list", None) or [],
            )
            normalized_route = str(resolved_route_model or normalized_model).strip().lower()
            if normalized_route.startswith("openai/~") or "openrouter" in normalized_route:
                resolved_route_provider = "openrouter"
        resolved_response_provider = ""
        if normalized_response_model:
            resolved_response_provider = self._resolve_configured_response_provider(
                normalized_model,
                normalized_response_model,
                getattr(self.config, "llm_model_list", None) or [],
            )
            if resolved_response_provider == "openrouter":
                return resolved_response_provider
        if normalized_usage_provider:
            return normalized_usage_provider
        if normalized_response_model:
            if resolved_response_provider:
                return resolved_response_provider
            if resolved_route_provider == "openrouter":
                return resolved_route_provider
            _wire_model, resolved_provider = resolved_model_provider_identity(
                normalized_response_model,
            )
            if resolved_provider:
                return resolved_provider
        if normalized_backend != "litellm" or not normalized_model:
            return normalized_provider
        return resolved_route_provider or normalized_provider or "openai"

    def _resolve_recorded_error_model(
        self,
        *,
        error: Any,
        fallback_model: str = "",
    ) -> str:
        """Preserve route/model diagnostics for LiteLLM configuration failures."""
        details = getattr(error, "details", None)
        if isinstance(details, dict):
            visited: set[int] = set()

            def _find_error_model(payload: Dict[str, Any]) -> str:
                payload_id = id(payload)
                if payload_id in visited:
                    return ""
                visited.add(payload_id)
                for key in ("last_model", "route_name"):
                    candidate = str(payload.get(key) or "").strip()
                    if candidate:
                        return candidate
                fallback_error = payload.get("fallback_error")
                if isinstance(fallback_error, dict):
                    nested_details = fallback_error.get("details")
                    if isinstance(nested_details, dict):
                        candidate = _find_error_model(nested_details)
                        if candidate:
                            return candidate
                    return _find_error_model(fallback_error)
                return ""

            candidate = _find_error_model(details)
            if candidate:
                return candidate
        backend = str(getattr(error, "backend", "") or "").strip()
        configured_model = str(getattr(self.config, "litellm_model", "") or "").strip()
        normalized_fallback_model = str(fallback_model or "").strip()
        if backend == "litellm":
            return normalized_fallback_model or configured_model or backend
        return normalized_fallback_model or backend

    def _get_output_language(self) -> str:
        """Return the truthful report language (zh/en/ko) for payload and directives."""
        return normalize_report_language(
            getattr(getattr(self, "config", None), "report_language", "zh")
        )

    def _get_review_language(self) -> str:
        # Structural/template language. Korean reuses the English scaffolding;
        # the Korean output directive is applied in the prompt builder.
        language = self._get_output_language()
        return "en" if language == "ko" else language

    def _get_template_review_language(self) -> str:
        return self._get_review_language()

    def _get_market_scope_name(self, review_language: str | None = None) -> str:
        review_language = review_language or self._get_review_language()
        if self.region == "us":
            return "US market" if review_language == "en" else "美股市场"
        if self.region == "hk":
            return "Hong Kong market" if review_language == "en" else "港股市场"
        if self.region == "jp":
            return "Japan market" if review_language == "en" else "日本市场"
        if self.region == "kr":
            return "Korea market" if review_language == "en" else "韩国市场"
        if review_language == "en":
            return "A-share market"
        return "A股市场"

    def _get_turnover_unit_label(self) -> str:
        """Return the turnover unit label for the current market/language."""
        if self.region == "us":
            return "USD bn" if self._get_review_language() == "en" else "十亿美元"
        if self.region == "hk":
            return "HKD bn" if self._get_review_language() == "en" else "十亿港元"
        if self.region == "jp":
            return "JPY bn" if self._get_review_language() == "en" else "十亿日元"
        if self.region == "kr":
            return "KRW bn" if self._get_review_language() == "en" else "十亿韩元"
        return "CNY 100m" if self._get_review_language() == "en" else "亿"

    def _format_turnover_value(self, amount_raw: float) -> str:
        """Format raw turnover according to market-specific units."""
        if amount_raw == 0.0:
            return "N/A"
        if self.region in ("us", "hk", "jp", "kr"):
            return f"{amount_raw / 1e9:.2f}"
        if amount_raw > 1e6:
            return f"{amount_raw / 1e8:.0f}"
        return f"{amount_raw:.0f}"

    def _get_index_change_arrow(self, change_pct: float) -> str:
        if change_pct == 0:
            return "⚪"
        color_scheme = getattr(getattr(self, "config", None), "market_review_color_scheme", "green_up")
        if color_scheme == "red_up":
            return "🔴" if change_pct > 0 else "🟢"
        return "🟢" if change_pct > 0 else "🔴"

    def _market_phase(self) -> str:
        """返回注入的市场阶段；未注入或非法值时回退 unknown，保持原有盘后口径。"""
        context = getattr(self, "market_phase_context", None)
        if isinstance(context, dict):
            phase = str(context.get("phase") or "").strip().lower()
            if phase in _REPORT_PHASE_LABELS_ZH:
                return phase
        return "unknown"

    def _market_phase_label(self, language: Optional[str] = None) -> str:
        """返回当前阶段的可读标签；unknown 返回空串，表示不追加任何时段标识。"""
        labels = (
            _REPORT_PHASE_LABELS_EN
            if (language or self._get_review_language()) == "en"
            else _REPORT_PHASE_LABELS_ZH
        )
        return labels.get(self._market_phase(), "")

    def _report_phase_kind(self) -> str:
        """把细分阶段归并为三种报告框架：premarket / intraday / postmarket。"""
        phase = self._market_phase()
        if phase in _PREMARKET_LIKE_PHASES:
            return "premarket"
        if phase in _INTRADAY_LIKE_PHASES:
            return "intraday"
        return "postmarket"

    def _get_effective_bar_date(self) -> str:
        """返回最新可复用完整日线日期，缺失时为空串。"""
        context = getattr(self, "market_phase_context", None)
        if isinstance(context, dict):
            return str(context.get("effective_daily_bar_date") or "").strip()
        return ""

    def _get_review_title(self, date: str) -> str:
        language = self._get_review_language()
        if language == "en":
            market_names = {
                "us": "US Market Recap",
                "hk": "HK Market Recap",
                "jp": "Japan Market Recap",
                "kr": "Korea Market Recap",
            }
            market_name = market_names.get(self.region, "A-share Market Recap")
            title = f"## {date} {market_name}"
        else:
            title = f"## {date} 大盘复盘"
        phase_label = self._market_phase_label(language)
        if not phase_label:
            return title
        if language == "en":
            return f"{title} ({phase_label})"
        return f"{title}（{phase_label}）"

    def _build_phase_banner_block(self, overview: MarketOverview) -> str:
        """渲染标题下方的时段说明行，明确报告是盘前预判、盘中快照还是盘后复盘。"""
        phase_label = self._market_phase_label()
        if not phase_label:
            return ""
        phase_kind = self._report_phase_kind()
        effective_date = self._get_effective_bar_date()
        if self._get_review_language() == "en":
            if phase_kind == "premarket":
                basis = effective_date or "the latest completed session"
                return (
                    f"> Report period: {phase_label} | Data basis: {basis} close; the current session "
                    "has not opened, so all market data below comes from the previous session."
                )
            if phase_kind == "intraday":
                return (
                    f"> Report period: {phase_label} | The session is still open; index levels and "
                    "turnover are an intraday snapshot and the daily bar is unfinished."
                )
            return f"> Report period: {phase_label} | Data basis: completed session close."
        if phase_kind == "premarket":
            basis = effective_date or "上一交易日"
            return (
                f"> 报告时段：{phase_label}｜数据口径：{basis} 收盘；今日尚未开盘，"
                "以下盘面数据均为上一交易日结果。"
            )
        if phase_kind == "intraday":
            return (
                f"> 报告时段：{phase_label}｜今日尚未收盘，指数与成交额为盘中快照，"
                "日线未完成，结论需收盘确认。"
            )
        return f"> 报告时段：{phase_label}｜数据口径：完整交易日收盘数据。"

    def _ensure_phase_header(self, report: str, overview: MarketOverview) -> str:
        """把时段说明固定插入报告标题下方，避免模型改写后丢失时段标识。"""
        banner = self._build_phase_banner_block(overview)
        if not banner or not report or banner in report:
            return report
        lines = report.splitlines()
        for index, line in enumerate(lines):
            if line.lstrip().startswith("## "):
                return "\n".join(lines[: index + 1] + ["", banner] + lines[index + 1 :])
        # 无标题的片段正文（如多市场合并前的片段）不加时段行，避免污染上层标题结构。
        return report

    def _build_phase_prompt_block(self) -> str:
        """复用统一的市场阶段提示词段落；失败时降级为空，不阻断复盘生成。"""
        context = getattr(self, "market_phase_context", None)
        if not isinstance(context, dict) or not context:
            return ""
        try:
            from src.market_phase_prompt import format_market_phase_prompt_section

            return format_market_phase_prompt_section(
                context,
                report_language=self._get_output_language(),
            )
        except Exception as exc:  # noqa: BLE001 - 时段提示失败不影响复盘
            logger.debug(
                "[大盘] %s action=build_phase_prompt status=failed error=%s",
                self._log_context(),
                exc,
            )
            return ""

    def _get_index_hint(self) -> str:
        if self._get_review_language() == "en":
            if self.region == "us":
                return "Analyze the key moves in the S&P 500, Nasdaq, Dow, and other major indices."
            if self.region == "hk":
                return "Analyze the key moves in the HSI, Hang Seng Tech, HSCEI, and other major indices."
            if self.region == "jp":
                return "Analyze the key moves in the Nikkei 225, TOPIX, and other major Japanese indices."
            if self.region == "kr":
                return "Analyze the key moves in the KOSPI, KOSDAQ, and other major Korean indices."
            return "Analyze the price action in the SSE, SZSE, ChiNext, and other major indices."
        return self.profile.prompt_index_hint

    def _get_strategy_prompt_block(self) -> str:
        if self.region == "hk" and self._get_review_language() == "en":
            return """## Strategy Blueprint: Hong Kong Market Regime Strategy
Focus on HSI trend, southbound flow dynamics, and sector rotation to define next-session risk posture.

### Strategy Principles
- Read market regime from HSI, HSTECH, and HSCEI alignment first.
- Track southbound capital flow as a key sentiment driver.
- Translate recap into actionable risk-on/risk-off stance with clear invalidation points.

### Analysis Dimensions
- Trend Regime: Classify the market as momentum, range, or risk-off.
  - Are HSI/HSTECH/HSCEI directionally aligned
  - Did volume confirm the move
  - Are key index levels reclaimed or lost
- Capital Flows: Map southbound flow and macro narrative into equity risk appetite.
  - Southbound net flow direction and magnitude
  - USD/HKD and China policy implications
  - Breadth and leadership concentration
- Sector Themes: Identify persistent leaders and vulnerable laggards.
  - Tech/internet platform trend persistence
  - Financials/property sensitivity to policy shifts
  - Defensive vs growth factor rotation

### Action Framework
- Risk-on: broad index breakout with expanding southbound participation.
- Neutral: mixed index signals; focus on selective relative strength.
- Risk-off: failed breakouts and rising volatility; prioritize capital preservation."""
        if self.region == "jp" and self._get_review_language() == "en":
            return """## Strategy Blueprint: Japan Market Regime Strategy
Focus on Nikkei 225, TOPIX, currency dynamics, and global risk appetite to define the next-session trading plan.

### Strategy Principles
- Read Nikkei 225 and TOPIX alignment first, then assess yen moves, semiconductor/export chains, and financials.
- Translate index conclusions into position sizing, trading pace, and risk-control actions.
- Base judgments only on available index data, news, and price action without inventing breadth or sector statistics.

### Analysis Dimensions
- Trend Regime: Classify Japan equities as advancing, range-bound, or defensive.
  - Are Nikkei 225 and TOPIX directionally aligned
  - Have key index ranges been reclaimed or lost
  - Are large-cap weights and growth chains moving together
- Macro & FX: Map yen, rates, and global risk appetite into equity impact.
  - Yen direction and implications for exporters
  - Bank of Japan and US Treasury yield narratives
  - Overseas technology and semiconductor read-through
- Theme Signals: Identify durable leadership and crowded areas to avoid.
  - Semiconductor, automation, and auto-chain persistence
  - Rotation between financials and domestic-demand stocks
  - Whether news catalysts confirm price action

### Action Framework
- Risk-on: major indices rise together with improving external risk appetite and stronger leadership.
- Neutral: index divergence or FX disruption; avoid chasing and wait for confirmation.
- Risk-off: major indices weaken or external risk rises; prioritize position control."""
        if self.region == "kr" and self._get_review_language() == "en":
            return """## Strategy Blueprint: Korea Market Regime Strategy
Focus on KOSPI, KOSDAQ, semiconductor heavyweights, and global technology risk appetite to define the next-session trading plan.

### Strategy Principles
- Read KOSPI and KOSDAQ alignment first, then assess heavyweight signals from Samsung Electronics, SK Hynix, and related technology leaders.
- Separate broad index beta, semiconductor cycle exposure, and growth-stock risk appetite.
- Base judgments only on available index data, news, and price action without inventing breadth or sector statistics.

### Analysis Dimensions
- Trend Regime: Classify Korea equities as advancing, range-bound, or defensive.
  - Are KOSPI and KOSDAQ directionally aligned
  - Are heavyweight technology names supporting the indices
  - Have key support or resistance levels been reclaimed or lost
- Technology Cycle: Map semiconductor, AI hardware, and global technology moves into Korea equity risk.
  - Memory and semiconductor-chain catalysts
  - US technology-market read-through
  - Foreign investor risk appetite signals
- Theme Signals: Identify durable leadership and crowded areas to avoid.
  - Rotation across batteries, autos, and internet platforms
  - KOSDAQ growth-stock risk appetite
  - Whether news catalysts confirm price action

### Action Framework
- Risk-on: KOSPI and KOSDAQ rise together with confirmed technology leadership and improving external risk appetite.
- Neutral: index or heavyweight divergence; keep sizing controlled and wait for confirmation.
- Risk-off: technology heavyweights weaken or external risk rises; prioritize drawdown control."""
        if self.region == "us" and self._get_review_language() == "zh":
            return """## 美股市场三段式复盘策略
聚焦指数趋势、宏观叙事与板块轮动，给出次日风控与仓位框架。

### 策略原则
- 先看标普500、纳斯达克、道琼斯是否同向，确认主线是否一致。
- 结合宏观与流动性指标，识别风险偏好是修复还是转弱。
- 将复盘输出映射为“进攻/均衡/防守”动作建议，并给出明确触发失效条件。

### 分析维度
- 趋势结构：明确市场处于上冲、震荡还是防守转向，判断是否存在关键支撑位背离。
- 资金与情绪：区分宏观政策、货币面与波动率对权益风险的影响。
- 主题线索：识别持续性最强的主题与板块轮动是否形成可交易主线。

### 行动框架
- 进攻：主板块联动上行且量能/风险位同步改善。
- 均衡：指数分化或量能未明显放大，仓位保守执行。
- 防守：突破失守且波动率抬升时，优先减码并保留反弹可交易性。"""
        if not (self.region == "cn" and self._get_review_language() == "en"):
            return self.strategy.to_prompt_block()
        return """## Strategy Blueprint: A-share Three-Phase Recap Strategy
Focus on index trend, liquidity, and sector rotation to shape the next-session trading plan.

### Strategy Principles
- Read index direction first, then confirm liquidity structure, and finally test sector persistence.
- Every conclusion must map to position sizing, trading pace, and risk-control actions.
- Base judgments on today's data and the latest 3-day news flow without inventing unverified information.

### Analysis Dimensions
- Trend Structure: Determine whether the market is in an uptrend, range, or defensive phase.
  - Are the SSE, SZSE, and ChiNext moving in the same direction
  - Is the market advancing on expanding volume or slipping on contracting volume
  - Have key support or resistance levels been reclaimed or broken
- Liquidity & Sentiment: Identify near-term risk appetite and market temperature.
  - Advance/decline breadth and limit-up/limit-down structure
  - Whether turnover is expanding or fading
  - Whether high-beta leaders are showing divergence
- Leading Themes: Distill tradable leadership and areas to avoid.
  - Whether leading sectors have clear event catalysts
  - Whether sector leaders are pulling the group higher
  - Whether weakness is broadening across lagging sectors

### Action Framework
- Offensive: indices rise in sync, turnover expands, and core themes strengthen.
- Balanced: index divergence or low-volume consolidation; keep sizing controlled and wait for confirmation.
- Defensive: indices weaken and laggards broaden; prioritize risk control and de-risking."""

    def _get_strategy_markdown_block(self, review_language: str | None = None) -> str:
        review_language = review_language or self._get_review_language()
        if self.region == "hk" and review_language == "en":
            return """### 6. Strategy Framework
- **Trend Regime**: Classify the market as momentum, range, or risk-off based on HSI/HSTECH/HSCEI alignment.
- **Capital Flows**: Track southbound flow direction and macro narrative for risk appetite signals.
- **Sector Themes**: Focus on tech/internet platform persistence and financials/property policy sensitivity.
"""
        if self.region == "jp" and review_language == "en":
            return """### 6. Strategy Framework
- **Trend Regime**: Classify Japan equities as advancing, range-bound, or defensive based on Nikkei 225/TOPIX alignment.
- **Macro & FX**: Track yen, rates, and global risk appetite for exporter and financial-sector implications.
- **Theme Signals**: Focus on semiconductor, automation, auto-chain, financial, and domestic-demand rotation.
"""
        if self.region == "kr" and review_language == "en":
            return """### 6. Strategy Framework
- **Trend Regime**: Classify Korea equities as advancing, range-bound, or defensive based on KOSPI/KOSDAQ alignment.
- **Technology Cycle**: Track semiconductor, AI hardware, and global technology read-through for market risk appetite.
- **Theme Signals**: Focus on battery, auto, internet-platform, and KOSDAQ growth-stock rotation.
"""
        if self.region == "us" and review_language == "zh":
            return """### 六、策略框架
- **趋势结构**：判断市场在进攻、震荡与防守中的状态是否一致。
- **资金与情绪**：结合波动率、宽度和主题轮动评估风险偏好。
- **主题主线**：识别可延续和可放大的行业主线与防守线索。
"""
        if not (self.region == "cn" and review_language == "en"):
            return self.strategy.to_markdown_block()
        return """### 6. Strategy Framework
- **Trend Structure**: Determine whether the market is in an uptrend, range, or defensive phase.
- **Liquidity & Sentiment**: Track breadth, turnover expansion, and whether leaders are diverging.
- **Leading Themes**: Focus on sectors with catalysts and sustained leadership while avoiding broadening weakness.
"""

    def _get_market_mood_text(self, mood_key: str, review_language: str | None = None) -> str:
        review_language = review_language or self._get_review_language()
        if review_language == "en":
            mapping = {
                "strong_up": "strong gains",
                "mild_up": "moderate gains",
                "mild_down": "mild losses",
                "strong_down": "clear weakness",
                "range": "range-bound trading",
            }
        else:
            mapping = {
                "strong_up": "强势上涨",
                "mild_up": "小幅上涨",
                "mild_down": "小幅下跌",
                "strong_down": "明显下跌",
                "range": "震荡整理",
            }
        return mapping[mood_key]

    def get_market_overview(self) -> MarketOverview:
        """
        获取市场概览数据
        
        Returns:
            MarketOverview: 市场概览数据对象
        """
        today = datetime.now().strftime('%Y-%m-%d')
        overview = MarketOverview(date=today)
        
        # 1. 获取主要指数行情（按 region 切换 A 股/美股）
        overview.indices = self._get_main_indices()

        # 2. 获取涨跌统计（A 股有，美股无等效数据）
        if self.profile.has_market_stats:
            self._get_market_statistics(overview)

        # 3. 获取板块涨跌榜（A 股有，美股暂无）
        if self.profile.has_sector_rankings:
            self._get_sector_rankings(overview)
            self._get_concept_rankings(overview)
        
        # 4. 获取北向资金（可选）
        # self._get_north_flow(overview)
        
        return overview

    
    def _get_main_indices(self) -> List[MarketIndex]:
        """获取主要指数实时行情"""
        indices = []

        try:
            logger.info("[大盘] %s action=get_main_indices status=start", self._log_context())

            # 使用 DataFetcherManager 获取指数行情（按 region 切换）
            data_list = self.data_manager.get_main_indices(region=self.region)

            if data_list:
                for item in data_list:
                    index = MarketIndex(
                        code=item['code'],
                        name=item['name'],
                        current=item['current'],
                        change=item['change'],
                        change_pct=item['change_pct'],
                        open=item['open'],
                        high=item['high'],
                        low=item['low'],
                        prev_close=item['prev_close'],
                        volume=item['volume'],
                        amount=item['amount'],
                        amplitude=item['amplitude']
                    )
                    indices.append(index)

            if not indices:
                logger.warning("[大盘] %s action=get_main_indices status=empty", self._log_context())
            else:
                logger.info(
                    "[大盘] %s action=get_main_indices status=success count=%d",
                    self._log_context(),
                    len(indices),
                )

        except Exception as e:
            logger.error("[大盘] %s action=get_main_indices status=failed error=%s", self._log_context(), e)

        return indices

    def _get_market_statistics(self, overview: MarketOverview):
        """获取市场涨跌统计"""
        try:
            logger.info("[大盘] %s action=get_market_stats status=start", self._log_context())

            stats = self.data_manager.get_market_stats(purpose=f"market_review:{self.region}")

            if stats:
                overview.up_count = stats.get('up_count', 0)
                overview.down_count = stats.get('down_count', 0)
                overview.flat_count = stats.get('flat_count', 0)
                overview.limit_up_count = stats.get('limit_up_count', 0)
                overview.limit_down_count = stats.get('limit_down_count', 0)
                overview.total_amount = stats.get('total_amount', 0.0)

                logger.info(
                    "[大盘] %s action=get_market_stats status=success up=%s down=%s flat=%s "
                    "limit_up=%s limit_down=%s amount=%.0f亿",
                    self._log_context(),
                    overview.up_count,
                    overview.down_count,
                    overview.flat_count,
                    overview.limit_up_count,
                    overview.limit_down_count,
                    overview.total_amount,
                )
            else:
                logger.warning("[大盘] %s action=get_market_stats status=empty", self._log_context())

        except Exception as e:
            logger.error("[大盘] %s action=get_market_stats status=failed error=%s", self._log_context(), e)

    def _get_sector_rankings(self, overview: MarketOverview):
        """获取板块涨跌榜"""
        try:
            logger.info("[大盘] %s action=get_sector_rankings status=start", self._log_context())

            top_sectors, bottom_sectors = self.data_manager.get_sector_rankings(5)

            if top_sectors or bottom_sectors:
                overview.top_sectors = top_sectors
                overview.bottom_sectors = bottom_sectors

                logger.info(
                    "[大盘] %s action=get_sector_rankings status=success top=%s bottom=%s",
                    self._log_context(),
                    [s['name'] for s in overview.top_sectors],
                    [s['name'] for s in overview.bottom_sectors],
                )
            else:
                logger.warning("[大盘] %s action=get_sector_rankings status=empty", self._log_context())

        except Exception as e:
            logger.error("[大盘] %s action=get_sector_rankings status=failed error=%s", self._log_context(), e)

    def _get_concept_rankings(self, overview: MarketOverview):
        """获取概念/题材涨跌榜（fail-open）。"""
        try:
            logger.info("[大盘] %s action=get_concept_rankings status=start", self._log_context())

            top_concepts, bottom_concepts = self.data_manager.get_concept_rankings(5)

            if top_concepts or bottom_concepts:
                overview.top_concepts = top_concepts
                overview.bottom_concepts = bottom_concepts

                logger.info(
                    "[大盘] %s action=get_concept_rankings status=success top=%s bottom=%s",
                    self._log_context(),
                    [s.get('name') for s in overview.top_concepts],
                    [s.get('name') for s in overview.bottom_concepts],
                )
            else:
                logger.warning("[大盘] %s action=get_concept_rankings status=empty", self._log_context())

        except Exception as e:
            logger.warning("[大盘] %s action=get_concept_rankings status=failed error=%s", self._log_context(), e)
    
    # def _get_north_flow(self, overview: MarketOverview):
    #     """获取北向资金流入"""
    #     try:
    #         logger.info("[大盘] 获取北向资金...")
    #         
    #         # 获取北向资金数据
    #         df = ak.stock_hsgt_north_net_flow_in_em(symbol="北上")
    #         
    #         if df is not None and not df.empty:
    #             # 取最新一条数据
    #             latest = df.iloc[-1]
    #             if '当日净流入' in df.columns:
    #                 overview.north_flow = float(latest['当日净流入']) / 1e8  # 转为亿元
    #             elif '净流入' in df.columns:
    #                 overview.north_flow = float(latest['净流入']) / 1e8
    #                 
    #             logger.info(f"[大盘] 北向资金净流入: {overview.north_flow:.2f}亿")
    #             
    #     except Exception as e:
    #         logger.warning(f"[大盘] 获取北向资金失败: {e}")
    
    def search_market_news(self) -> List[Dict]:
        """
        搜索市场新闻
        
        Returns:
            新闻列表
        """
        if not self.search_service:
            logger.warning(
                "[大盘] %s action=search_market_news status=skipped reason=no_search_service",
                self._log_context(),
            )
            return []
        
        all_news = []

        # 按 region 使用不同的新闻搜索词
        search_queries = self.profile.news_queries
        review_language = self._get_review_language()
        market_names = {
            "cn": "大盘" if review_language == "zh" else "A-share market",
            "us": "美股市场" if review_language == "zh" else "US market",
            "hk": "港股市场" if review_language == "zh" else "HK market",
            "jp": "日本股市" if review_language == "zh" else "Japan stock market",
            "kr": "韩国股市" if review_language == "zh" else "Korea stock market",
        }
        
        try:
            logger.info("[大盘] %s action=search_market_news status=start", self._log_context())
            
            # 根据 region 设置搜索上下文名称，避免美股搜索被解读为 A 股语境
            market_name = market_names.get(self.region, "大盘")
            for query in search_queries:
                response = self.search_service.search_stock_news(
                    stock_code="market",
                    stock_name=market_name,
                    max_results=3,
                    focus_keywords=query.split()
                )
                if response and response.results:
                    all_news.extend(response.results)
                    logger.info(
                        "[大盘] %s action=search_market_news status=query_success count=%d",
                        self._log_context(),
                        len(response.results),
                    )
            
            logger.info(
                "[大盘] %s action=search_market_news status=success count=%d",
                self._log_context(),
                len(all_news),
            )
            
        except Exception as e:
            logger.error("[大盘] %s action=search_market_news status=failed error=%s", self._log_context(), e)
        
        return all_news
    
    def generate_market_review(self, overview: MarketOverview, news: List) -> str:
        """
        使用大模型生成大盘复盘报告
        
        Args:
            overview: 市场概览数据
            news: 市场新闻列表 (SearchResult 对象列表)
            
        Returns:
            大盘复盘报告文本
        """
        backend_error = self._get_analyzer_generation_backend_config_error()
        if backend_error is not None:
            logger.error(
                "[大盘] %s action=generate_review status=failed error_type=%s error=%s",
                self._log_context(),
                type(backend_error).__name__,
                backend_error,
            )
            record_llm_run(
                success=False,
                provider=backend_error.provider or backend_error.backend,
                model=self._resolve_recorded_error_model(error=backend_error),
                call_type="market_review",
                error_type=type(backend_error).__name__,
                error_message=backend_error,
            )
            raise backend_error

        external_line = self._build_external_env_block()
        if not self.analyzer or not self.analyzer.is_available():
            logger.warning(
                "[大盘] %s action=generate_review status=fallback_template reason=no_analyzer",
                self._log_context(),
            )
            return self._generate_template_review(
                overview, news, external_line=external_line
            )

        # 构建 Prompt
        prompt = self._build_review_prompt(overview, news)

        logger.info("[大盘] %s action=generate_review status=start", self._log_context())
        # Use public analyzer APIs so diagnostics reflect the actual execution backend.
        llm_started_at = time.perf_counter()
        provider, model = self._get_analyzer_generation_backend_identity()
        try:
            record_llm_run_started(
                provider=provider,
                model=model,
                call_type="market_review",
            )
            generation_result = self._generate_market_review_with_metadata(
                prompt,
                provider=provider,
                model=model,
            )
            review = generation_result.text if generation_result else None
            generation_diagnostics = (
                getattr(generation_result, "diagnostics", None) if generation_result is not None else None
            )
            if generation_result is not None:
                model = generation_result.model or model
                usage_payload = getattr(generation_result, "usage", None)
                provider = self._resolve_recorded_provider(
                    provider=generation_result.provider or generation_result.backend or provider,
                    model=model,
                    backend=generation_result.backend or "",
                    usage_provider=(
                        usage_payload.get("provider") if isinstance(usage_payload, dict) else ""
                    ),
                    response_model=(
                        usage_payload.get("response_model") if isinstance(usage_payload, dict) else ""
                    ),
                )
        except Exception as exc:
            error_provider = getattr(exc, "provider", None) or getattr(exc, "backend", None) or provider
            error_model = self._resolve_recorded_error_model(
                error=exc,
                fallback_model=model,
            )
            record_llm_run(
                success=False,
                provider=error_provider,
                model=error_model,
                call_type="market_review",
                duration_ms=int((time.perf_counter() - llm_started_at) * 1000),
                error_type=type(exc).__name__,
                error_message=exc,
            )
            raise

        failed_all_models = (
            isinstance(generation_diagnostics, dict)
            and generation_diagnostics.get("reason") == "all_models_failed"
        )
        record_llm_run(
            success=bool(review),
            provider=provider,
            model=model,
            call_type="market_review",
            duration_ms=int((time.perf_counter() - llm_started_at) * 1000),
            error_type=None if review else ("AllModelsFailed" if failed_all_models else "EmptyResponse"),
            error_message=(
                None
                if review
                else (
                    generation_diagnostics
                    if failed_all_models
                    else "empty market review response"
                )
            ),
        )

        if review:
            logger.info(
                "[大盘] %s action=generate_review status=success length=%d",
                self._log_context(),
                len(review),
            )
            # Inject structured data tables into LLM prose sections
            return self._inject_data_into_review(
                review, overview, news, external_line=external_line
            )

        logger.warning(
            "[大盘] %s action=generate_review status=fallback_template reason=empty_llm_response",
            self._log_context(),
        )
        return self._generate_template_review(
            overview, news, external_line=external_line
        )

    def _get_analyzer_generation_backend_config_error(self) -> Optional[GenerationError]:
        """Return analyzer backend config errors without relying on dynamic mock attributes."""
        if self.analyzer is None:
            try:
                resolve_generation_backend_id(self.config)
                resolve_generation_fallback_backend_id(self.config)
            except GenerationError as exc:
                return exc
            return None
        missing = object()
        if getattr_static(self.analyzer, "get_generation_backend_config_error", missing) is missing:
            return None
        method = getattr(self.analyzer, "get_generation_backend_config_error", None)
        if not callable(method):
            return None
        error = method()
        return error if isinstance(error, GenerationError) else None

    def _get_configured_generation_backend_identity(self) -> tuple[str, str]:
        """Best-effort backend identity for legacy analyzers without metadata APIs."""
        backend_id = str(getattr(self.config, "generation_backend", "") or "").strip().lower()
        if not backend_id:
            backend_id = LITELLM_BACKEND_ID
        if backend_id in LOCAL_CLI_GENERATION_BACKEND_IDS:
            return backend_id, backend_id
        return backend_id, str(getattr(self.config, "litellm_model", "") or "")

    def _get_legacy_analyzer_generation_backend_identity(self) -> tuple[str, str]:
        """Return a neutral identity for injected analyzers that expose no metadata APIs."""
        return _LEGACY_ANALYZER_BACKEND_ID, _LEGACY_ANALYZER_BACKEND_ID

    def _get_analyzer_generation_backend_identity(self) -> tuple[str, str]:
        """Use analyzer metadata API when available, otherwise fall back to configured identity."""
        if self.analyzer is None:
            return self._get_configured_generation_backend_identity()
        missing = object()
        if getattr_static(self.analyzer, "get_generation_backend_identity", missing) is not missing:
            method = getattr(self.analyzer, "get_generation_backend_identity", None)
            if callable(method):
                return method()
        return self._get_legacy_analyzer_generation_backend_identity()

    def _generate_market_review_with_metadata(
        self,
        prompt: str,
        *,
        provider: str,
        model: str,
    ) -> Optional[GenerationResult]:
        """Support legacy analyzers that only implement the public generate_text() contract."""
        if self.analyzer is None:
            return None
        missing = object()
        if getattr_static(self.analyzer, "generate_text_with_metadata", missing) is not missing:
            method = getattr(self.analyzer, "generate_text_with_metadata", None)
            if callable(method):
                return method(
                    prompt,
                    max_tokens=8192,
                    temperature=0.7,
                )

        if getattr_static(self.analyzer, "generate_text", missing) is missing:
            raise AttributeError(
                "analyzer must implement generate_text_with_metadata() or generate_text()"
            )
        legacy_method = getattr(self.analyzer, "generate_text", None)
        if not callable(legacy_method):
            raise AttributeError(
                "analyzer must implement generate_text_with_metadata() or generate_text()"
            )
        review = legacy_method(
            prompt,
            max_tokens=8192,
            temperature=0.7,
        )
        if review is None:
            return None
        return GenerationResult(
            text=review,
            provider=provider,
            model=model,
            backend=provider,
            usage={},
        )

    def build_market_review_payload(
        self,
        overview: MarketOverview,
        news: List,
        report: str,
        market_light_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Build the structured market-review contract consumed by API, Web, and notifications."""
        language = self._get_output_language()
        sections = self._split_report_sections(report)
        title = self._extract_report_title(report) or self._get_review_title(overview.date).lstrip("# ").strip()
        light = (
            market_light_snapshot or self.build_market_light_snapshot(overview)
            if self._supports_market_light()
            else None
        )
        breadth_dimensions = None
        if isinstance(light, dict):
            dimensions = light.get("dimensions")
            if isinstance(dimensions, dict):
                breadth_dimensions = dimensions.get("breadth")

        breadth_supported = bool(self.profile.has_market_stats)
        if breadth_supported and isinstance(breadth_dimensions, dict) and "available" in breadth_dimensions:
            breadth_supported = bool(breadth_dimensions.get("available"))

        has_breadth_data = False
        if breadth_supported:
            if isinstance(breadth_dimensions, dict) and "available" in breadth_dimensions:
                has_breadth_data = bool(breadth_dimensions.get("available"))
            else:
                breadth_available = overview.up_count + overview.down_count + overview.flat_count > 0
                limit_available = overview.limit_up_count + overview.limit_down_count > 0
                has_breadth_data = bool(breadth_available or limit_available)

        payload = {
            "version": 1,
            "kind": "market_review",
            "region": self.region,
            "language": language,
            "color_scheme": getattr(
                getattr(self, "config", None),
                "market_review_color_scheme",
                "green_up",
            ),
            "title": title,
            "generated_at": datetime.now().isoformat(),
            "date": overview.date,
            "market_scope": self._get_market_scope_name(language),
            "indices": [idx.to_dict() for idx in overview.indices],
            "sectors": {
                "top": list(overview.top_sectors or []),
                "bottom": list(overview.bottom_sectors or []),
            },
            "concepts": {
                "top": list(overview.top_concepts or []),
                "bottom": list(overview.bottom_concepts or []),
            },
            "news": [self._normalize_news_item(item) for item in (news or [])[:8]],
            "sections": sections,
            "markdown_report": report,
        }

        phase_context = getattr(self, "market_phase_context", None)
        if isinstance(phase_context, dict) and phase_context:
            payload["market_phase"] = dict(phase_context)

        if light is not None:
            payload["market_light"] = light

        if has_breadth_data:
            payload["breadth"] = {
                "up_count": overview.up_count,
                "down_count": overview.down_count,
                "flat_count": overview.flat_count,
                "limit_up_count": overview.limit_up_count,
                "limit_down_count": overview.limit_down_count,
                "total_amount": overview.total_amount,
                "turnover_unit": self._get_turnover_unit_label(),
            }

        if self.region == "cn":
            retail_sentiment = RetailSentimentService(config=self.config).build_snapshot(
                overview=overview,
                news_items=list(news or []),
            )
            if retail_sentiment:
                payload["retail_sentiment_index"] = retail_sentiment

            sector_flow_service = SectorFlowService(config=self.config)
            sector_fund_flow = sector_flow_service.build_snapshot()
            if sector_fund_flow:
                payload["sector_fund_flow"] = sector_fund_flow
            elif sector_flow_service.is_enabled:
                # 功能已开启但数据源不可用时显式标记，前端显示降级提示而不是整块消失
                payload["sector_fund_flow_status"] = "unavailable"

        return payload

    def _supports_market_light(self) -> bool:
        return self.region in MARKET_LIGHT_REGIONS

    @staticmethod
    def _extract_report_title(report: str) -> str:
        for line in (report or "").splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                return stripped.lstrip("#").strip()
        return ""

    @classmethod
    def _split_report_sections(cls, report: str) -> List[Dict[str, str]]:
        text = (report or "").strip()
        if not text:
            return []
        matches = list(re.finditer(r"^(#{2,3})\s+(.+?)\s*$", text, flags=re.MULTILINE))
        if not matches:
            return [{"key": "full_review", "title": "Review", "markdown": text}]

        sections: List[Dict[str, str]] = []
        first_match = matches[0]
        starts_with_report_title = first_match.start() == 0 and first_match.group(1) == "##"
        content_start_index = 1 if starts_with_report_title else 0
        intro_start = first_match.end() if starts_with_report_title else 0
        intro_end = (
            matches[1].start()
            if starts_with_report_title and len(matches) > 1
            else (len(text) if starts_with_report_title else matches[0].start())
        )
        intro = text[intro_start:intro_end].strip()
        if intro:
            sections.append({"key": "overview", "title": "Overview", "markdown": intro})

        for index, match in enumerate(matches[content_start_index:], start=content_start_index):
            start = match.end()
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            title = match.group(2).strip()
            markdown = text[start:end].strip()
            if not markdown:
                continue
            key = re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff]+", "_", title).strip("_").lower()
            sections.append({
                "key": key or f"section_{index + 1}",
                "title": title,
                "markdown": markdown,
            })
        return sections

    @classmethod
    def _normalize_news_item(cls, item: Any) -> Dict[str, str]:
        return {
            "title": cls._compact_news_text(cls._get_news_field(item, "title"), limit=120),
            "snippet": cls._compact_news_text(cls._get_news_field(item, "snippet"), limit=260),
            "source": cls._compact_news_text(cls._get_news_field(item, "source"), limit=80),
            "published_date": cls._compact_news_text(cls._get_news_field(item, "published_date"), limit=40),
            "url": cls._compact_news_text(cls._get_news_field(item, "url"), limit=240),
        }
    
    def _inject_data_into_review(
        self,
        review: str,
        overview: MarketOverview,
        news: Optional[List] = None,
        *,
        external_line: str = "",
    ) -> str:
        """Inject structured data tables into the corresponding LLM prose sections."""
        # Build data blocks
        stats_block = self._build_stats_block(overview)
        external_block = external_line
        summary_block = "\n".join(
            part for part in (stats_block, external_block) if part
        )
        indices_block = self._build_indices_block(overview)
        sector_block = self._build_sector_block(overview)
        patterns = (
            _ENGLISH_SECTION_PATTERNS
            if self._get_review_language() == "en"
            else _CHINESE_SECTION_PATTERNS
        )

        if summary_block:
            review = self._insert_after_section(
                review,
                patterns["market_summary"],
                summary_block,
            )

        if indices_block:
            review = self._insert_after_section(
                review,
                patterns["index_commentary"],
                indices_block,
            )

        if sector_block:
            original_review = review
            review = self._insert_after_section(
                review,
                patterns["sector_highlights"],
                sector_block,
            )
            if review == original_review and sector_block not in review:
                fallback_heading = (
                    "### 4. Sector Highlights"
                    if self._get_review_language() == "en"
                    else "### 三、板块主线"
                )
                review = f"{review.rstrip()}\n\n{fallback_heading}\n{sector_block}\n"

        return review

    @staticmethod
    def _insert_after_section(text: str, heading_pattern: str, block: str) -> str:
        """Insert a data block at the end of a markdown section (before the next ### heading)."""
        import re
        # Find the heading
        match = re.search(heading_pattern, text)
        if not match:
            return text
        start = match.end()
        # Find the next ### heading after this one
        next_heading = re.search(r'\n###\s', text[start:])
        if next_heading:
            insert_pos = start + next_heading.start()
        else:
            # No next heading — append at end
            insert_pos = len(text)
        # Insert the block before the next heading, with spacing
        return text[:insert_pos].rstrip() + '\n\n' + block + '\n\n' + text[insert_pos:].lstrip('\n')

    def _build_external_env_block(self) -> str:
        """A股复盘固定输出美联储政策利率事实行；其它市场与失败场景不阻断。"""
        if self.region != "cn":
            return ""
        try:
            from src.services.macro_rate_context import (
                get_policy_rate_snapshot,
                render_cn_market_review_external_line,
            )

            return render_cn_market_review_external_line(get_policy_rate_snapshot())
        except Exception as exc:  # noqa: BLE001 - 外部环境失败不影响复盘
            logger.warning("%s 外部环境数据获取失败: %s", self._log_context(), exc)
            return ""

    @staticmethod
    def _market_stats_presence(overview: MarketOverview) -> Tuple[bool, bool, bool]:
        """Return (breadth, limit, turnover) availability so failed fetches are not rendered as zeros."""
        return (
            bool(overview.up_count or overview.down_count or overview.flat_count),
            bool(overview.limit_up_count or overview.limit_down_count),
            bool(overview.total_amount),
        )

    def _build_stats_block(self, overview: MarketOverview) -> str:
        """Build market statistics block."""
        has_breadth, has_limit, has_turnover = self._market_stats_presence(overview)
        has_stats = has_breadth or has_limit or has_turnover
        has_market_signal = bool(self._supports_market_light() and (overview.indices or has_stats))
        language = self._get_review_language()
        if not has_market_signal:
            if not self.profile.has_market_stats:
                return ""
            # A 股复盘必须给出当前基本情况：数据源整体失败时显式标注，不能静默留空。
            return (
                "> Market breadth, limit-up/down and turnover data are unavailable (data source error)."
                if language == "en"
                else "> 涨跌家数、涨跌停与两市成交额数据暂不可用（数据源异常）。"
            )
        light = self.build_market_light_snapshot(overview) if has_market_signal else None
        if language == "en":
            lines = []
            if isinstance(light, dict):
                lines.append(
                    f"- **Market Signal**: {light['score']}/100 "
                    f"({light['temperature_label']}, {light['label']})"
                    f" | Drivers: {'; '.join(light['reasons'])}"
                    f" | Guidance: {light['guidance']}"
                )
            if has_stats:
                breadth_values = (
                    f"Advancers {overview.up_count} / Decliners {overview.down_count} / "
                    f"Flat {overview.flat_count}"
                    if has_breadth
                    else "breadth data unavailable"
                )
                limit_values = (
                    f"Limit-up {overview.limit_up_count} / Limit-down {overview.limit_down_count}"
                    if has_limit
                    else "limit-up/down data unavailable"
                )
                turnover_values = (
                    f"Turnover {overview.total_amount:.0f} ({self._get_turnover_unit_label()})"
                    if has_turnover
                    else "turnover data unavailable"
                )
                if lines:
                    lines.append("")
                lines.append(f"- **Breadth**: {breadth_values}; {limit_values}; {turnover_values}")
            else:
                if self.profile.has_market_stats:
                    lines.append("- **Breadth**: data unavailable (data source error)")
            baseline_line = self._build_baseline_block(overview)
            if baseline_line:
                lines.append("")
                lines.append(baseline_line)
            return "\n".join(lines)
        lines = []
        score = light["score"] if isinstance(light, dict) else None
        label = light["temperature_label"] if isinstance(light, dict) else ""
        participation = overview.up_count + overview.down_count
        up_ratio = overview.up_count / participation if participation else 0.0
        limit_spread = overview.limit_up_count - overview.limit_down_count
        if isinstance(light, dict) and score is not None:
            lines.append(
                f"- **盘面信号**：{score}/100（{label}，{light['label']}）"
                f"｜依据：{'；'.join(light['reasons'])}｜建议：{light['guidance']}"
            )
        if has_stats:
            if lines:
                lines.append("")
            breadth_row = (
                f"{overview.up_count} / {overview.down_count} / {overview.flat_count}"
                if has_breadth
                else "数据暂不可用"
            )
            breadth_note = f"上涨占比(不含平盘) {up_ratio:.1%}" if participation else "-"
            limit_row = (
                f"{overview.limit_up_count} / {overview.limit_down_count}"
                if has_limit
                else "数据暂不可用"
            )
            limit_note = f"涨跌停差 {limit_spread:+d}" if has_limit else "-"
            turnover_row = f"{overview.total_amount:.0f} 亿" if has_turnover else "数据暂不可用"
            turnover_note = self._describe_turnover(overview.total_amount) if has_turnover else "-"
            lines.extend(
                [
                    "| 指标 | 数值 | 观察 |",
                    "|------|------|------|",
                    f"| 上涨/下跌/平盘 | {breadth_row} | {breadth_note} |",
                    f"| 涨停/跌停 | {limit_row} | {limit_note} |",
                    f"| 两市成交额 | {turnover_row} | {turnover_note} |",
                ]
            )
        else:
            if self.profile.has_market_stats:
                lines.append("- 涨跌家数与两市成交额：数据暂不可用（数据源异常）")
        baseline_line = self._build_baseline_block(overview)
        if baseline_line:
            if lines:
                lines.append("")
            lines.append(baseline_line)
        return "\n".join(lines)

    @staticmethod
    def _get_directional_index_changes(overview: MarketOverview) -> List[float]:
        """Exclude VIX volatility returns from the directional index average."""
        return [
            idx.change_pct
            for idx in overview.indices
            if idx.change_pct is not None
            and str(idx.code or "").strip().upper() not in {"VIX", "^VIX"}
        ]

    def build_market_light_snapshot(self, overview: MarketOverview) -> Dict[str, Any]:
        """Build a deterministic market-light snapshot from structured breadth data."""
        scores = self._build_market_light_scores(overview)
        score = int(scores["score"])
        temperature_label = str(scores["temperature_label"])
        if score >= 60:
            status = "green"
        elif score >= 40:
            status = "yellow"
        else:
            status = "red"

        if self._get_review_language() == "en":
            label_map = {
                "green": "risk-on",
                "yellow": "balanced",
                "red": "risk-off",
            }
            guidance_map = {
                "green": "Risk appetite is acceptable; focus on leading themes and position discipline.",
                "yellow": "Signals are mixed; keep position sizing moderate and wait for confirmation.",
                "red": "Risk is elevated; prioritize drawdown control and avoid chasing weak rebounds.",
            }
            reasons = self._build_market_light_reasons_en(overview, score)
        else:
            label_map = {
                "green": "可进攻",
                "yellow": "需观察",
                "red": "偏防守",
            }
            guidance_map = {
                "green": "风险偏好尚可，关注主线延续与仓位纪律。",
                "yellow": "信号分化，控制仓位并等待量价确认。",
                "red": "风险偏高，优先控制回撤，避免追高弱反弹。",
            }
            reasons = self._build_market_light_reasons_zh(overview, score)

        divergence_reason = str(scores.get("divergence_reason") or "").strip()
        if divergence_reason:
            # 背离描述已包含指数均值与上涨占比，去掉重复依据后置于首位，避免同一数据重复两遍
            duplicated_markers = (
                "上涨家数占比",
                "主要指数平均涨跌幅",
                "advancers ratio",
                "average major-index change",
            )
            reasons = [
                divergence_reason,
                *[
                    item
                    for item in reasons
                    if not any(marker in item for marker in duplicated_markers)
                ],
            ][:4]

        snapshot = MarketLightSnapshot(
            region=self.region,
            trade_date=overview.date,
            status=status,
            label=label_map[status],
            score=score,
            temperature_label=temperature_label,
            reasons=reasons,
            guidance=guidance_map[status],
            dimensions=scores["dimensions"],
            data_quality=str(scores["data_quality"]),
        )
        return snapshot.model_dump()

    def _build_market_light_reasons_zh(self, overview: MarketOverview, score: int) -> List[str]:
        participation = overview.up_count + overview.down_count
        up_ratio = overview.up_count / participation if participation else None
        reasons: List[str] = []
        if up_ratio is not None:
            if up_ratio >= 0.6:
                reasons.append(f"上涨家数占比 {up_ratio:.0%}，赚钱效应扩散")
            elif up_ratio <= 0.4:
                reasons.append(f"上涨家数占比 {up_ratio:.0%}，亏钱效应较强")
            else:
                reasons.append(f"上涨家数占比 {up_ratio:.0%}，市场分化")
        index_changes = self._get_directional_index_changes(overview)
        if index_changes:
            avg_change = sum(index_changes) / len(index_changes)
            reasons.append(f"主要指数平均涨跌幅 {avg_change:+.2f}%")
        if overview.limit_up_count or overview.limit_down_count:
            reasons.append(f"涨跌停差 {overview.limit_up_count - overview.limit_down_count:+d}")
        if not reasons and overview.total_amount:
            reasons.append(f"成交额 {overview.total_amount:.0f} 亿，{self._describe_turnover(overview.total_amount)}")
        if not reasons:
            reasons.append("结构化涨跌数据有限，按可用行情综合判断")
        return reasons[:4]

    def _build_market_light_reasons_en(self, overview: MarketOverview, score: int) -> List[str]:
        participation = overview.up_count + overview.down_count
        up_ratio = overview.up_count / participation if participation else None
        reasons: List[str] = []
        if up_ratio is not None:
            if up_ratio >= 0.6:
                reasons.append(f"advancers ratio {up_ratio:.0%}, breadth is expanding")
            elif up_ratio <= 0.4:
                reasons.append(f"advancers ratio {up_ratio:.0%}, downside pressure dominates")
            else:
                reasons.append(f"advancers ratio {up_ratio:.0%}, breadth is mixed")
        index_changes = self._get_directional_index_changes(overview)
        if index_changes:
            avg_change = sum(index_changes) / len(index_changes)
            reasons.append(f"average major-index change {avg_change:+.2f}%")
        if overview.limit_up_count or overview.limit_down_count:
            reasons.append(f"limit-up/down spread {overview.limit_up_count - overview.limit_down_count:+d}")
        if not reasons and overview.total_amount:
            reasons.append(f"turnover {overview.total_amount:.0f} ({self._get_turnover_unit_label()})")
        if not reasons:
            reasons.append("limited structured breadth data; using available market inputs")
        return reasons[:4]

    # 只为核心指数补均线，避免为全部指数逐个外呼拖慢复盘
    _TECHNICAL_INDEX_SUFFIXES = ("000001", "399001", "399006")
    _TECHNICAL_WINDOW = 20

    def _build_baseline_block(self, overview: MarketOverview) -> str:
        """渲染「前值对比」单行：对比同口径的历史落库数值，缺失时返回空串。"""
        baseline = getattr(self, "previous_baseline", None)
        if not isinstance(baseline, dict):
            return ""
        language = self._get_review_language()
        parts: List[str] = []

        prev_amount = baseline.get("total_amount")
        # 盘中成交额是未走完的累计值，与完整交易日直接对比会得出失真的“缩量”，此时跳过该行
        is_partial_session = self._report_phase_kind() == "intraday"
        if (
            not is_partial_session
            and isinstance(prev_amount, (int, float))
            and prev_amount > 0
            and overview.total_amount > 0
        ):
            delta = (overview.total_amount - prev_amount) / prev_amount * 100
            parts.append(
                f"turnover {prev_amount:.0f} → {overview.total_amount:.0f} ({delta:+.1f}%)"
                if language == "en"
                else f"成交额 {prev_amount:.0f} → {overview.total_amount:.0f} 亿（{delta:+.1f}%）"
            )

        prev_up = baseline.get("up_count")
        if isinstance(prev_up, int) and prev_up > 0 and overview.up_count > 0:
            parts.append(
                f"advancers {prev_up} → {overview.up_count}"
                if language == "en"
                else f"上涨 {prev_up} → {overview.up_count} 家"
            )

        prev_limit_up = baseline.get("limit_up_count")
        if isinstance(prev_limit_up, int) and prev_limit_up > 0 and overview.limit_up_count > 0:
            parts.append(
                f"limit-up {prev_limit_up} → {overview.limit_up_count}"
                if language == "en"
                else f"涨停 {prev_limit_up} → {overview.limit_up_count} 家"
            )

        prev_indices = baseline.get("indices")
        if isinstance(prev_indices, dict):
            mood_code = str(getattr(self.profile, "mood_index_code", "") or "").strip()
            mood_index = next(
                (
                    idx
                    for idx in overview.indices
                    if mood_code and (idx.code == mood_code or idx.code.endswith(mood_code))
                ),
                None,
            )
            if mood_index is not None:
                prev_mood = prev_indices.get(mood_index.name)
                if isinstance(prev_mood, dict):
                    try:
                        prev_change = float(prev_mood.get("change_pct"))
                    except (TypeError, ValueError):
                        prev_change = None
                    if prev_change is not None:
                        parts.append(
                            f"{mood_index.name} {prev_change:+.2f}% → {mood_index.change_pct:+.2f}%"
                        )

        if not parts:
            return ""
        trade_date = str(baseline.get("date") or "").strip()
        label = "Previous session" if language == "en" else "前值对比"
        suffix = ""
        if trade_date:
            suffix = f" ({trade_date})" if language == "en" else f"（{trade_date}）"
        separator = " | " if language == "en" else "｜"
        return f"- **{label}**{suffix}：{separator.join(parts)}"

    def _get_index_technicals(self, overview: MarketOverview) -> Dict[str, Dict[str, float]]:
        """计算核心指数的 MA5/MA20 与 20 日区间（仅 A 股，取数失败降级为空）。"""
        if self.region != "cn":
            return {}
        cache = getattr(self, "_index_technicals_cache", None)
        if isinstance(cache, dict) and cache.get("date") == overview.date:
            cached = cache.get("value")
            return cached if isinstance(cached, dict) else {}

        result: Dict[str, Dict[str, float]] = {}
        data_manager = getattr(self, "data_manager", None)
        if data_manager is not None:
            for idx in overview.indices:
                code = str(idx.code or "").strip().lower()
                if not code or not any(code.endswith(suffix) for suffix in self._TECHNICAL_INDEX_SUFFIXES):
                    continue
                stats = self._fetch_index_technical_stats(data_manager, idx.code)
                if stats:
                    result[idx.code] = stats
        self._index_technicals_cache = {"date": overview.date, "value": result}
        return result

    def _fetch_index_technical_stats(
        self,
        data_manager: Any,
        code: str,
    ) -> Dict[str, float]:
        """取单只指数近 30 根日线并计算均线与区间，任一异常返回空字典。"""
        try:
            daily_data, _source = data_manager.get_daily_data(code, days=30)
        except Exception as exc:  # noqa: BLE001 - 技术面属于增强项，失败不影响复盘
            logger.warning(
                "[大盘] %s action=get_index_technicals code=%s status=failed error=%s",
                self._log_context(),
                code,
                exc,
            )
            return {}
        if daily_data is None or getattr(daily_data, "empty", True):
            return {}

        closes = self._extract_numeric_series(daily_data, ("收盘", "close"))
        if len(closes) < self._TECHNICAL_WINDOW:
            return {}
        highs = self._extract_numeric_series(daily_data, ("最高", "high"))
        lows = self._extract_numeric_series(daily_data, ("最低", "low"))
        window_closes = closes[-self._TECHNICAL_WINDOW:]
        highs = highs[-self._TECHNICAL_WINDOW:] or window_closes
        lows = lows[-self._TECHNICAL_WINDOW:] or window_closes
        return {
            "ma5": sum(closes[-5:]) / 5,
            "ma20": sum(window_closes) / self._TECHNICAL_WINDOW,
            "range_high": max(highs),
            "range_low": min(lows),
        }

    @staticmethod
    def _extract_numeric_series(daily_data: Any, candidates: Tuple[str, ...]) -> List[float]:
        columns = getattr(daily_data, "columns", None)
        if columns is None:
            return []
        for name in candidates:
            if name not in columns:
                continue
            values: List[float] = []
            for raw in daily_data[name].tolist():
                try:
                    values.append(float(raw))
                except (TypeError, ValueError):
                    continue
            if values:
                return values
        return []

    def _build_index_technicals_block(self, overview: MarketOverview) -> str:
        """渲染核心指数均线位置与 20 日区间，用一行数值给出支撑/压力锚点。"""
        technicals = self._get_index_technicals(overview)
        if not technicals:
            return ""
        language = self._get_review_language()
        if language == "en":
            lines = [
                "#### Moving Average & 20-Day Range",
                "| Index | MA5 | MA20 | vs MA20 | 20-Day Range |",
                "|-------|-----|------|---------|--------------|",
            ]
        else:
            lines = [
                "#### 均线与20日区间",
                "| 指数 | MA5 | MA20 | 距MA20 | 20日区间 |",
                "|------|-----|------|--------|----------|",
            ]
        for idx in overview.indices:
            stats = technicals.get(idx.code)
            if not stats:
                continue
            # 行情异常时 current 可能为 0，此时偏离度没有意义，整行跳过而不是输出 -100%
            if not idx.current or idx.current <= 0:
                continue
            deviation = (
                (idx.current / stats["ma20"] - 1) * 100 if stats.get("ma20") else 0.0
            )
            lines.append(
                f"| {idx.name} | {stats['ma5']:.2f} | {stats['ma20']:.2f} | {deviation:+.2f}% | "
                f"{stats['range_low']:.0f}–{stats['range_high']:.0f} |"
            )
        return "\n".join(lines) if len(lines) > 3 else ""

    def _get_indices_last_column_label(self) -> str:
        """指数点位列表头随阶段切换，避免盘前用上一交易日收盘价冒充“最新”。"""
        phase_kind = self._report_phase_kind()
        if self._get_review_language() == "en":
            if phase_kind == "premarket":
                return "Prev Close"
            if phase_kind == "intraday":
                return "Last (Intraday)"
            return "Last"
        if phase_kind == "premarket":
            return "上一交易日收盘"
        if phase_kind == "intraday":
            return "最新（盘中）"
        return "最新"

    def _build_indices_block(self, overview: MarketOverview) -> str:
        """构建指数行情表格"""
        if not overview.indices:
            # 指数行情是「当前基本情况」的核心，取数失败时显式标注，不能整块消失。
            return (
                "> Index quotes are unavailable (data source error); this section relies on "
                "available news and sentiment data only."
                if self._get_review_language() == "en"
                else "> 指数行情数据暂不可用（数据源异常），本节仅基于可用新闻与情绪数据判断。"
            )
        if self._get_review_language() == "en":
            lines = [
                f"| Index | {self._get_indices_last_column_label()} | Change % | "
                f"Turnover ({self._get_turnover_unit_label()}) |",
                "|-------|------|----------|-----------------|",
            ]
        else:
            lines = [
                f"| 指数 | {self._get_indices_last_column_label()} | 涨跌幅 | 成交额(亿) |",
                "|------|------|--------|-----------|",
            ]
        for idx in overview.indices:
            arrow = self._get_index_change_arrow(idx.change_pct)
            amount_raw = idx.amount or 0.0
            amount_str = self._format_turnover_value(amount_raw)
            lines.append(
                f"| {idx.name} | {idx.current:.2f} | {arrow} {idx.change_pct:+.2f}% | {amount_str} |"
            )
        technicals_block = self._build_index_technicals_block(overview)
        if technicals_block:
            return "\n".join(lines) + "\n\n" + technicals_block
        return "\n".join(lines)

    def _build_sector_block(self, overview: MarketOverview) -> str:
        """Build industry and concept ranking blocks."""
        if (
            not overview.top_sectors
            and not overview.bottom_sectors
            and not overview.top_concepts
            and not overview.bottom_concepts
        ):
            return ""
        lines = []
        language = self._get_review_language()

        def append_pair(title: str, name_label: str, up_rows: List[Dict], down_rows: List[Dict]) -> None:
            """领涨/领跌并排展示，3 行即可覆盖主要信息，避免四张 5 行表占据版面。"""
            if not up_rows and not down_rows:
                return
            if lines:
                lines.append("")
            up_label = "Leader" if language == "en" else "领涨"
            down_label = "Laggard" if language == "en" else "领跌"
            change_label = "Change" if language == "en" else "涨跌幅"
            lines.extend([
                title,
                f"| {up_label} | {change_label} | {down_label} | {change_label} |",
                "|------|--------|------|--------|",
            ])
            for rank in range(3):
                up_item = up_rows[rank] if rank < len(up_rows) else {}
                down_item = down_rows[rank] if rank < len(down_rows) else {}
                lines.append(
                    f"| {up_item.get('name', '-')} | {self._format_signed_pct(up_item.get('change_pct'))} | "
                    f"{down_item.get('name', '-')} | {self._format_signed_pct(down_item.get('change_pct'))} |"
                )

        industry_label = "Industry" if language == "en" else "行业板块"
        concept_label = "Concept" if language == "en" else "概念板块"
        append_pair(f"#### {industry_label} Top 3", industry_label, overview.top_sectors, overview.bottom_sectors)
        append_pair(f"#### {concept_label} Top 3", concept_label, overview.top_concepts, overview.bottom_concepts)
        return "\n".join(lines)

    def _build_news_block(self, news: List) -> str:
        """Build a compact source-aware news catalyst list for the rendered report."""
        if not news:
            return ""
        language = self._get_review_language()
        if language == "en":
            lines = [
                "#### News Catalysts",
            ]
        else:
            lines = [
                "#### 近三日市场线索",
            ]

        for idx, item in enumerate(news[:5], 1):
            lines.append(self._format_news_catalyst_line(idx, item, language=language))
        return "\n".join(lines)

    @staticmethod
    def _news_freshness_guard(review_date: str, language: str) -> str:
        """新闻时效约束：禁止把历史新闻外推成当日催化。"""
        date_text = str(review_date or "").strip()
        if language == "en":
            anchor = f"the review date ({date_text})" if date_text else "the review date"
            return (
                f"\n\n> Freshness rule: every item above carries its publish time. "
                f"Items dated before {anchor} are historical: cite the original date and state "
                "that the market has already digested them; never present them as today's catalyst. "
                "Items with unknown publish time are background only."
            )
        anchor = f"复盘日（{date_text}）" if date_text else "复盘日"
        return (
            f"\n\n> 时效约束：上面每条新闻都带发布时间。发布时间早于{anchor}的条目属于历史信息，"
            "引用时必须写明原始日期，并说明其对盘面的影响已被消化，不得当作今日新增催化；"
            "发布时间未知的条目只能作为背景，不得作为当日催化。"
        )

    @staticmethod
    def _get_news_field(item: Any, field: str) -> str:
        if hasattr(item, field):
            value = getattr(item, field, "") or ""
        elif isinstance(item, dict):
            value = item.get(field, "") or ""
        else:
            value = ""
        return str(value).strip()

    @classmethod
    def _format_news_catalyst_line(cls, idx: int, item: Any, *, language: str = "zh") -> str:
        fallback_title = "Untitled catalyst" if language == "en" else "未命名线索"
        title = cls._compact_news_text(cls._get_news_field(item, "title"), limit=90) or fallback_title
        source = cls._compact_news_text(cls._get_news_field(item, "source"), limit=40)
        date_text = cls._compact_news_text(cls._get_news_field(item, "published_date"), limit=24)
        url = cls._compact_news_text(cls._get_news_field(item, "url"), limit=0)
        title_text = cls._escape_markdown_link_label(title)
        if url:
            title_text = f"[{title_text}]({url})"
        meta_parts = [part for part in (source, date_text) if part]
        if language == "en":
            meta = f" ({' / '.join(meta_parts)})" if meta_parts else ""
        else:
            meta = f"（{' / '.join(meta_parts)}）" if meta_parts else ""
        return f"- {idx}. {title_text}{meta}"

    @staticmethod
    def _compact_news_text(value: str, *, limit: int) -> str:
        text = " ".join(str(value or "").split())
        if limit <= 0 or len(text) <= limit:
            return text
        return text[: max(0, limit - 3)].rstrip() + "..."

    @staticmethod
    def _format_optional_number(value: float) -> str:
        return "N/A" if value in (None, 0, 0.0) else f"{value:.2f}"

    @staticmethod
    def _format_optional_pct(value: float) -> str:
        return "N/A" if value in (None, 0, 0.0) else f"{value:.2f}%"

    @staticmethod
    def _format_signed_pct(value: Any) -> str:
        try:
            numeric_value = float(value)
        except (TypeError, ValueError):
            return "N/A"
        return f"{numeric_value:+.2f}%"

    @classmethod
    def _format_ranking_summary(cls, rows: List[Dict], limit: int = 3) -> str:
        parts = []
        for item in (rows or [])[:limit]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            parts.append(f"{name}({cls._format_signed_pct(item.get('change_pct'))})")
        return ", ".join(parts)

    @staticmethod
    def _escape_markdown_link_label(value: str) -> str:
        return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")

    @staticmethod
    def _describe_turnover(total_amount: float) -> str:
        if total_amount >= 15000:
            return "高活跃度"
        if total_amount >= 9000:
            return "中等活跃"
        if total_amount > 0:
            return "缩量观望"
        return "暂无数据"

    def _build_market_light_scores(self, overview: MarketOverview) -> Dict[str, Any]:
        """Build the canonical Market Light scores used by reports and alerts."""

        participants = overview.up_count + overview.down_count
        breadth_available = bool(self.profile.has_market_stats and participants > 0)
        breadth_score = 50
        if breadth_available:
            breadth_score = int(overview.up_count / participants * 100)

        index_changes = self._get_directional_index_changes(overview)
        index_available = bool(index_changes)
        index_score = 50
        if index_available:
            avg_change = sum(index_changes) / len(index_changes)
            index_score = int(max(0, min(100, 50 + avg_change * 12)))

        limit_total = overview.limit_up_count + overview.limit_down_count
        limit_available = bool(self.profile.has_market_stats and limit_total > 0)
        limit_score = 50
        if limit_available:
            limit_score = int(overview.limit_up_count / limit_total * 100)

        dimensions = {
            "breadth": {"score": breadth_score, "available": breadth_available},
            "index": {"score": index_score, "available": index_available},
            "limit": {"score": limit_score, "available": limit_available},
        }

        if not index_available:
            data_quality = "unavailable"
        elif all(dimension["available"] for dimension in dimensions.values()):
            data_quality = "ok"
        else:
            data_quality = "partial"

        score = int(round(breadth_score * 0.45 + index_score * 0.35 + limit_score * 0.20))
        if self._get_review_language() == "en":
            if score >= 70:
                label = "risk-on"
            elif score >= 55:
                label = "constructive"
            elif score >= 40:
                label = "mixed"
            else:
                label = "defensive"
        else:
            if score >= 70:
                label = "强势"
            elif score >= 55:
                label = "偏暖"
            elif score >= 40:
                label = "震荡"
            else:
                label = "偏弱"

        # 数值一致性守卫：综合分由个股宽度主导时，温度标签可能与指数方向自相矛盾
        # （如「55/100 偏暖」但主要指数全线收绿），此时改用「结构分化」并显式给出背离事实。
        divergence_reason = self._build_breadth_index_divergence_reason(
            overview,
            index_score=index_score,
            breadth_score=breadth_score,
            index_available=index_available,
            breadth_available=breadth_available,
        )
        if divergence_reason:
            label = "divergent" if self._get_review_language() == "en" else "结构分化"

        return {
            "score": score,
            "temperature_label": label,
            "dimensions": dimensions,
            "data_quality": data_quality,
            "divergence_reason": divergence_reason,
        }

    def _build_breadth_index_divergence_reason(
        self,
        overview: MarketOverview,
        *,
        index_score: int,
        breadth_score: int,
        index_available: bool,
        breadth_available: bool,
    ) -> str:
        """指数与个股宽度明显反向时返回背离事实描述，用于修正温度标签并作为依据。"""
        if not index_available or not breadth_available:
            return ""
        index_changes = self._get_directional_index_changes(overview)
        if not index_changes:
            return ""
        participants = overview.up_count + overview.down_count
        if participants <= 0:
            return ""
        up_ratio = overview.up_count / participants
        avg_change = sum(index_changes) / len(index_changes)
        language = self._get_review_language()

        index_down_breadth_up = all(change < 0 for change in index_changes) and up_ratio > 0.5
        index_up_breadth_down = all(change > 0 for change in index_changes) and up_ratio < 0.5
        if not (index_down_breadth_up or index_up_breadth_down):
            return ""

        if language == "en":
            direction = "indices down while breadth up" if index_down_breadth_up else "indices up while breadth down"
            return (
                f"breadth/index divergence ({direction}): average index change {avg_change:+.2f}%, "
                f"advancers ratio {up_ratio:.0%}"
            )
        direction = "指数全跌但个股偏强" if index_down_breadth_up else "指数全涨但个股偏弱"
        return (
            f"指数与个股背离（{direction}）：主要指数平均 {avg_change:+.2f}%，"
            f"上涨家数占比 {up_ratio:.0%}"
        )

    def _build_market_temperature(self, overview: MarketOverview) -> tuple[int, str]:
        scores = self._build_market_light_scores(overview)
        score = int(scores["score"])
        label = str(scores["temperature_label"])
        return score, label

    def _build_output_template_sections(self, review_language: str) -> str:
        """Build LLM output sections according to market data capabilities."""
        # 交易计划章节名随阶段切换：盘前是当日开盘计划，盘中是收盘前计划，盘后写下一交易日计划。
        phase_kind = self._report_phase_kind()
        plan_title = "明日交易计划"
        outlook_title = "Outlook"
        if phase_kind == "premarket":
            plan_title = "今日交易计划"
            outlook_title = "Opening Plan"
        elif phase_kind == "intraday":
            plan_title = "收盘前计划"
            outlook_title = "Session Plan"

        if review_language == "en":
            if self.profile.has_market_stats and self.profile.has_sector_rankings:
                return f"""### 3. Fund Flows
(Interpret what turnover, participation, and flow signals imply.)

### 4. Sector Highlights
(Distinguish industry-sector moves from concept/theme moves, then analyze drivers and persistence.)

### 5. {outlook_title}
(Provide the near-term outlook based on price action and news.)

### 6. Risk Alerts
(List the main risks to monitor.)

### 7. Strategy Plan
(Provide an offensive/balanced/defensive stance, a position-sizing guideline, one invalidation trigger, and end with "For reference only, not investment advice.")"""

            section_number = 3
            sections: List[str] = []
            if self.profile.has_market_stats:
                sections.append(f"""### {section_number}. Fund Flows
(Interpret only the provided turnover, participation, breadth, and flow signals.)""")
                section_number += 1
            if self.profile.has_sector_rankings:
                sections.append(f"""### {section_number}. Sector Highlights
(Analyze only the provided industry-sector and concept/theme rankings.)""")
                section_number += 1
            sections.extend([
                f"""### {section_number}. News Catalysts
(Connect recent news to index price action and macro/external-market clues. Do not infer unsupported breadth, fund-flow, or sector-ranking data.)""",
                f"""### {section_number + 1}. {outlook_title}
(Provide the near-term outlook based on index price action and the available news.)""",
                f"""### {section_number + 2}. Risk Alerts
(List the main risks to monitor.)""",
                f"""### {section_number + 3}. Strategy Plan
(Provide an offensive/balanced/defensive stance, a position-sizing guideline, one invalidation trigger, and end with "For reference only, not investment advice.")""",
            ])
            return "\n\n".join(sections)

        if self.profile.has_market_stats and self.profile.has_sector_rankings:
            return f"""### 三、板块主线
（区分行业板块与概念题材，分析领涨/领跌背后的逻辑、持续性和是否形成主线）

### 四、资金与情绪
（解读成交额、涨跌停结构、市场宽度和风险偏好）

### 五、消息催化
（结合近三日新闻，提炼真正影响明日交易的催化或扰动）

### 六、{plan_title}
（给出进攻/均衡/防守结论、仓位区间、关注方向、回避方向和一个触发失效条件）

### 七、风险提示
（列出需要关注的风险点；最后补充“建议仅供参考，不构成投资建议”。）"""

        numerals = ["一", "二", "三", "四", "五", "六", "七", "八"]
        section_number = 3
        sections: List[str] = []

        def add_section(title: str, hint: str) -> None:
            nonlocal section_number
            sections.append(f"### {numerals[section_number - 1]}、{title}\n{hint}")
            section_number += 1

        if self.profile.has_sector_rankings:
            add_section("板块主线", "（仅分析已提供的行业板块与概念题材榜单，不扩展未提供的数据）")
        if self.profile.has_market_stats:
            add_section("资金与情绪", "（仅解读已提供的成交额、涨跌停结构、市场宽度和风险偏好数据）")
        add_section(
            "消息催化",
            "（结合近三日新闻和指数表现，提炼真正影响明日交易的催化或扰动；不要推断未提供的资金流、市场宽度或板块榜）",
        )
        add_section(plan_title, "（给出进攻/均衡/防守结论、仓位区间、关注方向、回避方向和一个触发失效条件）")
        add_section("风险提示", "（列出需要关注的风险点；最后补充“建议仅供参考，不构成投资建议”。）")
        return "\n\n".join(sections)

    def _build_review_prompt(self, overview: MarketOverview, news: List) -> str:
        """构建复盘报告 Prompt"""
        review_language = self._get_review_language()
        # Korean reuses the English structural template but the model is told to
        # write the entire shell, headings, guidance and conclusion in Korean.
        shell_language_label = "Korean (한국어)" if self._get_output_language() == "ko" else "English"

        # 指数行情信息（简洁格式，不用emoji）；有均线时补 MA20 偏离与 20 日区间作为支撑压力锚点
        index_technicals = self._get_index_technicals(overview)
        indices_text = ""
        for idx in overview.indices:
            direction = "↑" if idx.change_pct > 0 else "↓" if idx.change_pct < 0 else "-"
            line = f"- {idx.name}: {idx.current:.2f} ({direction}{abs(idx.change_pct):.2f}%)"
            stats = index_technicals.get(idx.code)
            if stats and stats.get("ma20") and idx.current and idx.current > 0:
                deviation = (idx.current / stats["ma20"] - 1) * 100
                if review_language == "en":
                    line += (
                        f" | MA5 {stats['ma5']:.2f} | MA20 {stats['ma20']:.2f} "
                        f"({deviation:+.2f}% vs MA20) | 20-day range "
                        f"{stats['range_low']:.0f}-{stats['range_high']:.0f}"
                    )
                else:
                    line += (
                        f"｜MA5 {stats['ma5']:.2f}｜MA20 {stats['ma20']:.2f}"
                        f"（距 {deviation:+.2f}%）｜20日区间 "
                        f"{stats['range_low']:.0f}-{stats['range_high']:.0f}"
                    )
            indices_text += line + "\n"

        baseline_block = self._build_baseline_block(overview)
        
        # 板块信息
        top_sectors_text = self._format_ranking_summary(overview.top_sectors)
        bottom_sectors_text = self._format_ranking_summary(overview.bottom_sectors)
        top_concepts_text = self._format_ranking_summary(overview.top_concepts)
        bottom_concepts_text = self._format_ranking_summary(overview.bottom_concepts)
        
        # 新闻信息 - 支持 SearchResult 对象或字典
        news_text = ""
        for i, n in enumerate(news[:6], 1):
            # 兼容 SearchResult 对象和字典
            title = self._compact_news_text(self._get_news_field(n, "title"), limit=90)
            snippet = self._compact_news_text(self._get_news_field(n, "snippet"), limit=220)
            source = self._compact_news_text(self._get_news_field(n, "source"), limit=60)
            published_date = self._compact_news_text(self._get_news_field(n, "published_date"), limit=30)
            url = self._compact_news_text(self._get_news_field(n, "url"), limit=180)
            if not published_date:
                published_date = "date unknown" if review_language == "en" else "日期未知"
            meta_parts = [part for part in (source, published_date) if part]
            meta = f" ({' / '.join(meta_parts)})" if meta_parts else ""
            url_line = f"\n   URL: {url}" if url else ""
            news_text += f"{i}. {title}{meta}\n   {snippet or '-'}{url_line}\n"
        
        # 按 region 组装市场概况与板块区块（美股/港股/日韩无涨跌家数、板块数据）
        stats_block = ""
        sector_block = ""
        data_limits_block = ""
        has_breadth, has_limit, has_turnover = self._market_stats_presence(overview)
        if review_language == "en":
            if self.profile.has_market_stats:
                breadth_line = (
                    f"Advancers: {overview.up_count} | Decliners: {overview.down_count} | "
                    f"Flat: {overview.flat_count}"
                    if has_breadth
                    else "Advancers / Decliners / Flat: data unavailable (breadth API error)"
                )
                limit_line = (
                    f"Limit-up: {overview.limit_up_count} | Limit-down: {overview.limit_down_count}"
                    if has_limit
                    else "Limit-up / Limit-down: data unavailable"
                )
                turnover_line = (
                    f"Turnover: {overview.total_amount:.0f} ({self._get_turnover_unit_label()})"
                    if has_turnover
                    else "Turnover: data unavailable"
                )
                stats_block = f"""## Market Breadth
- {breadth_line}
- {limit_line}
- {turnover_line}"""

            if self.profile.has_sector_rankings:
                sector_block = f"""## Sector / Theme Performance
Industry leading: {top_sectors_text if top_sectors_text else "N/A"}
Industry lagging: {bottom_sectors_text if bottom_sectors_text else "N/A"}
Concept leading: {top_concepts_text if top_concepts_text else "N/A"}
Concept lagging: {bottom_concepts_text if bottom_concepts_text else "N/A"}"""

            data_limit_lines = []
            if not self.profile.has_market_stats:
                data_limit_lines.append(
                    "- Market breadth, aggregate turnover, participation, and fund-flow signals are not available for this market."
                )
            if not self.profile.has_sector_rankings:
                data_limit_lines.append("- Sector/theme ranking data is not available for this market.")
            if data_limit_lines:
                data_limits_block = "## Data Limits\n" + "\n".join(data_limit_lines)
        else:
            if self.profile.has_market_stats:
                breadth_line = (
                    f"上涨: {overview.up_count} 家 | 下跌: {overview.down_count} 家 | "
                    f"平盘: {overview.flat_count} 家"
                    if has_breadth
                    else "上涨/下跌/平盘: 数据暂不可用（涨跌家数接口异常）"
                )
                limit_line = (
                    f"涨停: {overview.limit_up_count} 家 | 跌停: {overview.limit_down_count} 家"
                    if has_limit
                    else "涨停/跌停: 数据暂不可用"
                )
                turnover_line = (
                    f"两市成交额: {overview.total_amount:.0f} 亿元"
                    if has_turnover
                    else "两市成交额: 数据暂不可用"
                )
                stats_block = f"""## 市场概况
- {breadth_line}
- {limit_line}
- {turnover_line}"""

            if self.profile.has_sector_rankings:
                sector_block = f"""## 板块表现
行业领涨: {top_sectors_text if top_sectors_text else "暂无数据"}
行业领跌: {bottom_sectors_text if bottom_sectors_text else "暂无数据"}
概念领涨: {top_concepts_text if top_concepts_text else "暂无数据"}
概念领跌: {bottom_concepts_text if bottom_concepts_text else "暂无数据"}"""

            data_limit_lines = []
            if not self.profile.has_market_stats:
                data_limit_lines.append("- 该市场暂无涨跌家数、涨跌停、成交额汇总、参与度或资金流信号。")
            if not self.profile.has_sector_rankings:
                data_limit_lines.append("- 该市场暂无行业板块/概念题材涨跌榜。")
            if data_limit_lines:
                data_limits_block = "## 数据边界\n" + "\n".join(data_limit_lines)

        # 市场阶段约束：盘前/盘中/盘后分别限定可用口径，unknown 时不插入任何额外约束
        phase_kind = self._report_phase_kind()
        phase_label = self._market_phase_label(review_language)
        phase_block = self._build_phase_prompt_block()
        effective_bar_date = self._get_effective_bar_date()
        phase_requirement_en = ""
        phase_requirement_zh = ""
        if phase_kind == "premarket":
            basis_en = effective_bar_date or "the latest completed session"
            phase_requirement_en = (
                f"- Phase discipline: this is a {phase_label} report. Do not describe today's session as closed or finished; "
                f"index, breadth, and turnover figures are {basis_en} close data, and the plan must target today's session.\n"
            )
            phase_requirement_zh = (
                f"- 【时段】当前为{phase_label}，禁止描述「今日已收盘/今日全天走势」；指数、涨跌家数与成交额均为"
                f"{effective_bar_date or '上一交易日'}收盘口径，交易计划面向今日盘中。\n"
            )
        elif phase_kind == "intraday":
            phase_requirement_en = (
                f"- Phase discipline: this is a {phase_label} report. The session is still open, so mark data as an "
                "intraday snapshot, never as a full-day close, and end with what still needs close confirmation.\n"
            )
            phase_requirement_zh = (
                f"- 【时段】当前为{phase_label}，今日尚未收盘；描述指数与成交额时必须标注「盘中/截至当前」，"
                "禁止使用「全天/收盘」口径，并说明哪些结论仍需收盘确认。\n"
            )

        data_no_indices_hint = (
            "注意：由于行情数据获取失败，请主要根据【市场新闻】进行定性分析和总结，不要编造具体的指数点位。"
            if not indices_text
            else ""
        )
        if review_language == "en":
            data_no_indices_hint = (
                "Note: Market data fetch failed. Rely mainly on [Market News] for qualitative analysis. Do not invent index levels."
                if not indices_text
                else ""
            )
            indices_placeholder = indices_text if indices_text else "Data unavailable (index quote API error)"
            news_placeholder = news_text if news_text else "No relevant news"
            news_placeholder += self._news_freshness_guard(overview.date, review_language)
            data_boundary_requirement = (
                "- Respect Data Limits: do not invent or over-interpret unsupported breadth, fund-flow, turnover, participation, or sector-ranking data.\n"
                if data_limits_block
                else ""
            )
            market_summary_hint = (
                "2-3 sentences summarizing overall market tone, index moves, and liquidity."
                if self.profile.has_market_stats
                else "2-3 sentences summarizing overall market tone, index moves, and available news context."
            )
            if phase_kind == "premarket":
                market_summary_hint = (
                    "2-3 sentences recapping the previous session's close (state the date) "
                    "and the key tension for today's open."
                )
            elif phase_kind == "intraday":
                market_summary_hint = (
                    "2-3 sentences describing the current intraday state (not yet closed) "
                    "and the key tension before the close."
                )
        else:
            indices_placeholder = indices_text if indices_text else "数据暂不可用（指数行情接口异常）"
            news_placeholder = news_text if news_text else "暂无相关新闻"
            news_placeholder += self._news_freshness_guard(overview.date, review_language)
            data_boundary_requirement = (
                "- 严格遵守数据边界：未提供涨跌家数、资金流、成交额汇总或板块榜时，不要编造或过度解读。\n"
                if data_limits_block
                else ""
            )
            market_summary_hint = (
                "2-3句话概括指数、涨跌家数、成交额和情绪温度，明确“强势/偏暖/震荡/偏弱”判断"
                if self.profile.has_market_stats
                else "2-3句话概括指数表现、新闻线索和整体风险状态，不要补写未提供的市场宽度或资金流数据"
            )
            if phase_kind == "premarket":
                market_summary_hint = "2-3句话概括上一交易日收盘状态（写明日期）和今日开盘前的核心矛盾"
            elif phase_kind == "intraday":
                market_summary_hint = "2-3句话概括当前盘中状态（截至报告时刻、未收盘）和收盘前的核心矛盾"

        output_template_sections = self._build_output_template_sections(review_language)
        zh_market_scope_name = self._get_market_scope_name("zh")
        zh_report_title = f"{overview.date} 大盘复盘"
        if self.region in ("jp", "kr"):
            zh_report_title = f"{overview.date} {zh_market_scope_name}大盘复盘"
        if phase_label:
            zh_report_title = f"{zh_report_title}（{phase_label}）"
        workflow_body = (
            "先给结论，再按数据表、主线、催化、计划展开"
            if self.profile.has_market_stats or self.profile.has_sector_rankings
            else "先给结论，再按指数、新闻催化和计划展开"
        )
        workflow_hint = (
            f"报告要像交易员盘后工作台：{workflow_body}"
            if phase_kind == "postmarket"
            else f"报告要像交易员盘前、盘中工作台：{workflow_body}"
        )
        intro_hint = "一句话给出今日市场状态、核心矛盾和明日优先观察方向。"
        if phase_kind == "premarket":
            intro_hint = "一句话给出上一交易日状态、核心矛盾和今日优先观察方向。"
        elif phase_kind == "intraday":
            intro_hint = "一句话给出当前盘中状态、核心矛盾和收盘前优先观察方向。"

        if review_language == "en":
            report_title = self._get_review_title(overview.date).removeprefix("## ").strip()
            return f"""You are a professional {self._get_market_scope_name('en')} analyst. Please produce a concise market recap report based on the data below.

[Requirements]
- Output pure Markdown only
- No JSON
- No code blocks
- Use emoji sparingly in headings (at most one per heading)
- The entire fixed shell, headings, guidance, and conclusion must be in {shell_language_label}
{data_boundary_requirement}
- Be concise: keep the whole report under 900 words, at most 3 bullets per section, and state each statistic only once
- Be concrete: every conclusion must be followed by a verifiable number or price level
- Sector commentary: cover only the top 3 absolute movers, do not list every sector
- Wording discipline: never describe an all-red index day as "broad rally / risk-on / constructive", and never use "plunge / crash" when the absolute daily move is below 0.5%
- Baseline discipline: when citing a previous-session comparison, always state the comparison date; if no baseline is provided, do not claim volume expansion or contraction
{phase_requirement_en}
---

# Today's Market Data

{phase_block}
## Date
{overview.date}

## Major Indices
{indices_placeholder}

{stats_block}

{baseline_block}

{sector_block}

{data_limits_block}

## Market News
{news_placeholder}

{data_no_indices_hint}

{self._get_strategy_prompt_block()}

---

# Output Template (follow this structure)

## {report_title}

### 1. Market Summary
({market_summary_hint})

### 2. Index Commentary
({self._get_index_hint()})

{output_template_sections}

---

Output the report content directly, no extra commentary.
"""

        # A 股场景使用中文提示语
        return f"""你是一位专业的{self._get_market_scope_name('zh')}分析师，请根据以下数据生成一份结构化的{self._get_market_scope_name('zh')}大盘复盘报告。

【重要】输出要求：
- 必须输出纯 Markdown 文本格式
- 禁止输出 JSON 格式
- 禁止输出代码块
- emoji 仅在标题处少量使用（每个标题最多1个）
- {workflow_hint}
- 不要重复列出已由系统注入的表格数据；正文负责解释表格背后的含义
{data_boundary_requirement}
- 【简洁】全文控制在 900 字以内，每个章节最多 3 条要点，同一数据（成交额、家数、涨跌停）只说明一次，后续不得复述
- 【直观】每个结论后面必须跟一个可验证的数字或点位，没有数据支撑的判断不要写
- 【板块】只点评涨跌幅绝对值最大的前 3 个板块，不要逐条罗列
- 【措辞】主要指数全部收跌时不得使用「普涨/普涨行情/偏暖/强势」等表述；单日涨跌幅绝对值小于 0.5% 时不得使用「大跌/暴跌」
- 【前值】引用前值对比时必须写明对比基期日期；未提供前值时不得判定「放量/缩量」
{phase_requirement_zh}
---

# 今日市场数据

{phase_block}
## 日期
{overview.date}

## 主要指数
{indices_placeholder}

{stats_block}

{baseline_block}

{sector_block}

{data_limits_block}

## 市场新闻
{news_placeholder}

{data_no_indices_hint}

{self._get_strategy_prompt_block()}

---

# 输出格式模板（请严格按此格式输出）

## {zh_report_title}

> {intro_hint}

### 一、盘面总览
（{market_summary_hint}）

### 二、指数结构
（{self._get_index_hint()}，说明谁在护盘、谁在拖累，以及关键支撑/压力）

{output_template_sections}

---

请直接输出复盘报告内容，不要输出其他说明文字。
"""
    
    def _generate_template_review(
        self,
        overview: MarketOverview,
        news: List,
        *,
        external_line: str = "",
    ) -> str:
        """使用模板生成复盘报告（无大模型时的备选方案）"""
        template_language = self._get_template_review_language()
        phase_kind = self._report_phase_kind()
        mood_code = self.profile.mood_index_code
        # 根据 mood_index_code 查找对应指数
        # cn: mood_code="000001"，idx.code 可能为 "sh000001"（以 mood_code 结尾）
        # us: mood_code="SPX"，idx.code 直接为 "SPX"
        mood_index = next(
            (
                idx
                for idx in overview.indices
                if idx.code == mood_code or idx.code.endswith(mood_code)
            ),
            None,
        )
        if mood_index:
            if mood_index.change_pct > 1:
                market_mood = self._get_market_mood_text("strong_up", template_language)
            elif mood_index.change_pct > 0:
                market_mood = self._get_market_mood_text("mild_up", template_language)
            elif mood_index.change_pct > -1:
                market_mood = self._get_market_mood_text("mild_down", template_language)
            else:
                market_mood = self._get_market_mood_text("strong_down", template_language)
        else:
            market_mood = self._get_market_mood_text("range", template_language)
        
        # 指数行情（简洁格式）
        indices_text = ""
        for idx in overview.indices[:4]:
            marker = self._get_index_change_arrow(idx.change_pct)
            indices_text += f"- **{idx.name}**: {idx.current:.2f} ({marker} {idx.change_pct:+.2f}%)\n"
        
        # 板块信息
        separator = ", " if template_language == "en" else "、"
        top_text = separator.join([s['name'] for s in overview.top_sectors[:3]])
        bottom_text = separator.join([s['name'] for s in overview.bottom_sectors[:3]])
        top_concept_text = separator.join([s['name'] for s in overview.top_concepts[:3]])
        bottom_concept_text = separator.join([s['name'] for s in overview.bottom_concepts[:3]])

        if template_language == "en":
            stats_section = ""
            if self._supports_market_light() or self.profile.has_market_stats:
                stats_block = self._build_stats_block(overview)
                if stats_block:
                    stats_section = f"""
### 3. Breadth & Liquidity
{stats_block}
"""
            sector_section = ""
            if self.profile.has_sector_rankings and (top_text or bottom_text or top_concept_text or bottom_concept_text):
                sector_section = f"""
### 4. Sector / Theme Highlights
- **Industry Leaders**: {top_text or "N/A"}
- **Industry Laggards**: {bottom_text or "N/A"}
- **Concept Leaders**: {top_concept_text or "N/A"}
- **Concept Laggards**: {bottom_concept_text or "N/A"}
"""
            if phase_kind == "premarket":
                mood_subject = f"The previous {self._get_market_scope_name(template_language)} session"
            elif phase_kind == "intraday":
                mood_subject = f"Today's {self._get_market_scope_name(template_language)} session so far"
            else:
                mood_subject = f"Today's {self._get_market_scope_name(template_language)}"
            report = f"""{self._get_review_title(overview.date)}

### 1. Market Summary
{mood_subject} showed **{market_mood}**.

### 2. Major Indices
{indices_text or "- No index data available"}
{stats_section}
{sector_section}
### 5. Risk Alerts
Market conditions can change quickly. The data above is for reference only and does not constitute investment advice.

{self._get_strategy_markdown_block(template_language)}

---
*Review Time: {datetime.now().strftime('%H:%M')}*
"""
            return report

        market_labels = {"cn": "A股", "us": "美股", "hk": "港股", "jp": "日股", "kr": "韩股"}
        market_label = market_labels.get(self.region, "A股")
        dashboard_block = (
            self._build_stats_block(overview)
            if self._supports_market_light() or self.profile.has_market_stats
            else ""
        )
        indices_block = self._build_indices_block(overview)
        sector_block = self._build_sector_block(overview) if self.profile.has_sector_rankings else ""
        summary_focus = (
            "指数承接、成交额变化和板块持续性"
            if self.profile.has_market_stats and self.profile.has_sector_rankings
            else "指数承接、消息催化和整体风险状态"
        )
        market_summary_block = (
            dashboard_block
            if dashboard_block
            else (
                "暂无市场宽度数据。"
                if self.profile.has_market_stats
                else "- 当前以主要指数与可用新闻线索评估整体风险状态。"
            )
        )
        external_block = external_line
        if external_block:
            market_summary_block = f"{market_summary_block}\n{external_block}"
        sector_section = (
            f"""
### 三、板块主线
{sector_block or "- 暂无板块涨跌榜数据。"}
"""
            if self.profile.has_sector_rankings
            else ""
        )
        funds_section = (
            """
### 四、资金与情绪
- 结合成交额和涨跌家数看，当前更适合等待确认，避免仅凭单一热点追高。
"""
            if self.profile.has_market_stats
            else ""
        )
        if phase_kind == "premarket":
            mood_line = f"上一交易日{market_label}市场整体呈现**{market_mood}**态势，今日开盘优先观察{summary_focus}。"
        elif phase_kind == "intraday":
            mood_line = f"今日{market_label}市场盘中呈**{market_mood}**状态（未收盘），收盘前优先观察{summary_focus}。"
        else:
            mood_line = f"今日{market_label}市场整体呈现**{market_mood}**态势，优先观察{summary_focus}。"
        return f"""{self._get_review_title(overview.date)}

> {mood_line}

### 一、盘面总览
{market_summary_block}

### 二、指数结构
{indices_block or indices_text or "暂无指数数据。"}
{sector_section}
{funds_section}

### 五、消息催化
- 暂无可用新闻时，应降低对题材持续性的确定性判断。

{self._get_strategy_markdown_block(template_language)}

### 七、风险提示
- 市场有风险，投资需谨慎。以上数据仅供参考，不构成投资建议。

---
*复盘时间: {datetime.now().strftime('%H:%M')}*
"""
    
    def _run_daily_review_parts(self) -> MarketLightReviewResult:
        """Run market review once and keep report/snapshot on the same overview."""
        logger.info("========== 开始大盘复盘分析 ==========")

        # 1. 获取市场概览
        overview = self.get_market_overview()

        # 2. 搜索市场新闻
        news = self.search_market_news()
        news = self._merge_persisted_market_intelligence(news)

        # 3. 生成复盘报告
        report = self.generate_market_review(overview, news)
        report = self._ensure_phase_header(report, overview)
        snapshot = self.build_market_light_snapshot(overview) if self._supports_market_light() else None
        structured_payload = self.build_market_review_payload(
            overview,
            news,
            report,
            snapshot,
        )

        logger.info("========== 大盘复盘分析完成 ==========")

        return MarketLightReviewResult(
            overview=overview,
            report=report,
            market_light_snapshot=snapshot,
            structured_payload=structured_payload,
        )

    def _merge_persisted_market_intelligence(self, news: List) -> List:
        """Merge local persisted market intelligence and search news with bounded prompt/payload slot preservation."""
        search_news = list(news or [])
        merged_local = []
        seen_urls = {
            self._get_news_field(item, "url")
            for item in search_news
            if self._get_news_field(item, "url")
        }
        try:
            service = IntelligenceService(config=self.config)
            service.refresh_auto_sources()
            payload = service.list_items(
                scope_type="market",
                market=self.region,
                published_days=max(1, int(self.config.get_effective_news_window_days() or 1)),
                page=1,
                page_size=6,
            )
            for item in payload.get("items", []):
                if not isinstance(item, dict):
                    continue
                url = str(item.get("url") or "")
                if url and url in seen_urls:
                    continue
                seen_urls.add(url)
                merged_local.append({
                    "title": item.get("title") or "未命名资讯",
                    "snippet": item.get("summary") or "",
                    "source": item.get("source") or item.get("source_name") or "local-intel",
                    "published_date": item.get("published_at") or "",
                    "url": "" if url.startswith("no-url:intel:") else url,
                })
        except Exception as exc:
            logger.debug("[大盘] %s action=load_local_intelligence status=failed error=%s", self._log_context(), exc)
        merged_news = []
        merged_local_index = 0
        merged_search_index = 0
        while merged_local_index < len(merged_local) or merged_search_index < len(search_news):
            if merged_local_index < len(merged_local):
                merged_news.append(merged_local[merged_local_index])
                merged_local_index += 1
            if merged_search_index < len(search_news):
                merged_news.append(search_news[merged_search_index])
                merged_search_index += 1
        return merged_news

    def run_daily_review(self) -> str:
        """
        执行每日大盘复盘流程

        Returns:
            复盘报告文本
        """
        return self.run_daily_review_with_snapshot().report

    def run_daily_review_with_snapshot(self) -> MarketLightReviewResult:
        """Run daily review and return the report plus its structured Market Light snapshot."""
        return self._run_daily_review_parts()


# 测试入口
if __name__ == "__main__":
    import sys
    sys.path.insert(0, '.')
    
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s | %(levelname)-8s | %(name)-20s | %(message)s',
    )
    
    analyzer = MarketAnalyzer()
    
    # 测试获取市场概览
    overview = analyzer.get_market_overview()
    print(f"\n=== 市场概览 ===")
    print(f"日期: {overview.date}")
    print(f"指数数量: {len(overview.indices)}")
    for idx in overview.indices:
        print(f"  {idx.name}: {idx.current:.2f} ({idx.change_pct:+.2f}%)")
    print(f"上涨: {overview.up_count} | 下跌: {overview.down_count}")
    print(f"成交额: {overview.total_amount:.0f}亿")
    
    # 测试生成模板报告
    report = analyzer._generate_template_review(overview, [])
    print(f"\n=== 复盘报告 ===")
    print(report)
