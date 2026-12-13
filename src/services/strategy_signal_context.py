# -*- coding: utf-8 -*-
"""把策略机械判定渲染成可注入分析提示词的文本块。

定位：LLM 负责解释与叙事，这里的公式结果负责「确定性事实」。
两者冲突时要求模型说明原因，而不是让公式结果直接覆盖判断。

约束：
- 只读本地日线（不新增网络请求）；
- 任一环节失败返回 ``None``，提示词退回原样（fail-open）；
- 日线不足或缺少今日开盘价时，对应策略显式标注跳过，不臆造结论。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import pandas as pd

from src.indicators.strategy_signals import (
    StrategySignal,
    bull_trend_signal,
    gap_down_limit_up_signal,
    rsrs_momentum_signal,
)

logger = logging.getLogger(__name__)

SIGNAL_LOOKBACK_DAYS = 300
SIGNAL_MIN_BARS = 30
RSRS_INDEX_CANDIDATES = ("sh000300", "000300", "sz399300")

_LABELS: Dict[str, Dict[str, str]] = {
    "zh": {
        "title": "## 🧮 策略机械判定（公式计算，与你的判断并列参考）",
        "note": "以下由确定性公式基于日线计算，不是 LLM 判断；若你的结论与公式冲突，必须在理由中说明原因。",
        "triggered": "触发",
        "not_triggered": "未触发",
        "score": "评分调整",
        "basis": "基准",
        "basis_self": "个股自身（近似）",
        "approx": "近似窗口",
        "as_of": "数据截止",
        "skipped_gap": "今日开盘价未取得，本期跳过",
        "skip_insufficient": "日线不足，跳过",
    },
    "en": {
        "title": "## 🧮 Mechanical Strategy Signals (formula-based, parallel reference)",
        "note": "Computed deterministically from daily bars, not by the LLM; if your conclusion conflicts with a formula, explain why.",
        "triggered": "triggered",
        "not_triggered": "not triggered",
        "score": "score delta",
        "basis": "benchmark",
        "basis_self": "self (approximate)",
        "approx": "approximate window",
        "as_of": "as of",
        "skipped_gap": "today open unavailable, skipped",
        "skip_insufficient": "insufficient daily bars, skipped",
    },
    "ko": {
        "title": "## 🧮 기계적 전략 신호 (수식 기반 병행 참고)",
        "note": "일봉 데이터로 결정론적으로 계산된 값이며 LLM 판단이 아닙니다. 결론이 수식과 다르면 이유를 설명해야 합니다.",
        "triggered": "충족",
        "not_triggered": "미충족",
        "score": "점수 조정",
        "basis": "기준",
        "basis_self": "자기 자신(근사)",
        "approx": "근사 구간",
        "as_of": "데이터 기준",
        "skipped_gap": "당일 시가 없음, 건너뜀",
        "skip_insufficient": "일봉 부족, 건너뜀",
    },
}


def _labels(report_language: str) -> Dict[str, str]:
    return _LABELS.get(str(report_language or "zh").lower(), _LABELS["zh"])


def _load_frame(db_manager, code: str) -> Optional[pd.DataFrame]:
    try:
        rows = db_manager.get_latest_data(code, days=SIGNAL_LOOKBACK_DAYS) or []
    except Exception as exc:  # noqa: BLE001 - 读库失败不应影响分析
        logger.debug("[策略信号] 读取 %s 日线失败: %s", code, exc)
        return None
    if len(rows) < SIGNAL_MIN_BARS:
        return None

    records: List[Dict[str, Any]] = []
    for row in rows:
        values = [
            getattr(row, "open", None),
            getattr(row, "high", None),
            getattr(row, "low", None),
            getattr(row, "close", None),
            getattr(row, "volume", None),
        ]
        if any(value is None for value in values):
            continue
        records.append(
            {
                "date": getattr(row, "date", None),
                "open": float(values[0]),
                "high": float(values[1]),
                "low": float(values[2]),
                "close": float(values[3]),
                "volume": float(values[4]),
            }
        )
    if len(records) < SIGNAL_MIN_BARS:
        return None

    frame = pd.DataFrame(records)
    if frame["date"].notna().any():
        frame = frame.sort_values("date")
    return frame.reset_index(drop=True)


def _code_candidates(code: str) -> List[str]:
    """库里的代码格式不统一（``600685`` / ``sh600685`` / ``SH600685``），逐个尝试。"""

    raw = str(code or "").strip()
    digits = "".join(ch for ch in raw if ch.isdigit())
    candidates: List[str] = []
    for item in (raw, digits):
        if item and item not in candidates:
            candidates.append(item)
    if len(digits) == 6:
        prefix = "sh" if digits[0] in "56" else "sz"
        for item in (f"{prefix}{digits}", f"{prefix.upper()}{digits}"):
            if item not in candidates:
                candidates.append(item)
    return candidates


def _load_frame_with_candidates(db_manager, code: str) -> Optional[pd.DataFrame]:
    for candidate in _code_candidates(code):
        frame = _load_frame(db_manager, candidate)
        if frame is not None:
            return frame
    return None


def _load_index_frame(db_manager) -> Optional[pd.DataFrame]:
    for candidate in RSRS_INDEX_CANDIDATES:
        frame = _load_frame(db_manager, candidate)
        if frame is not None:
            return frame
    return None


def _format_signal_line(signal: StrategySignal, labels: Dict[str, str]) -> str:
    state = labels["triggered"] if signal.triggered else labels["not_triggered"]
    reasons = "；".join(signal.reasons[:3]) if signal.reasons else ""
    line = f"- `{signal.strategy}`：{state}｜{labels['score']} {signal.score_delta:+d}｜{signal.verdict}"
    if reasons:
        line += f"｜{reasons}"
    return line


def _today_open(context: Optional[Dict[str, Any]]) -> Optional[float]:
    if not isinstance(context, dict):
        return None
    today = context.get("today")
    if not isinstance(today, dict):
        return None
    raw = today.get("open")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def render_signal_summary(
    signals: List[StrategySignal],
    *,
    report_language: str = "zh",
    as_of: Optional[str] = None,
    rsrs_basis: Optional[str] = None,
    rsrs_approx: bool = False,
    skipped: Optional[List[str]] = None,
) -> str:
    """渲染提示词片段；``signals`` 为空时返回空串。"""

    if not signals:
        return ""
    labels = _labels(report_language)
    lines = [labels["title"], ""]
    for signal in signals:
        lines.append(_format_signal_line(signal, labels))
    for item in skipped or []:
        lines.append(f"- `{item}`：{labels['skip_insufficient']}")
    if rsrs_basis:
        suffix = f"（{labels['approx']}）" if rsrs_approx else ""
        basis_text = labels["basis_self"] if rsrs_basis == "self" else rsrs_basis
        lines.append("")
        lines.append(f"> RSRS {labels['basis']}：{basis_text}{suffix}")
    if as_of:
        lines.append(f"> {labels['as_of']}：{as_of}")
    lines.append(f"> {labels['note']}")
    return "\n".join(lines) + "\n\n"


def build_strategy_signal_summary(
    code: str,
    *,
    db_manager=None,
    context: Optional[Dict[str, Any]] = None,
    report_language: str = "zh",
) -> Optional[str]:
    """构建可直接拼进提示词的策略判定文本；不可用时返回 ``None``。"""

    if db_manager is None:
        try:
            from src.storage import DatabaseManager

            db_manager = DatabaseManager.get_instance()
        except Exception as exc:  # noqa: BLE001
            logger.debug("[策略信号] 初始化数据库失败: %s", exc)
            return None

    frame = _load_frame_with_candidates(db_manager, code)
    if frame is None:
        logger.info("[策略信号] %s 无可用日线，跳过机械判定", code)
        return None

    index_frame = _load_index_frame(db_manager)
    rsrs = rsrs_momentum_signal(frame, index_df=index_frame)

    signals: List[StrategySignal] = [bull_trend_signal(frame), rsrs]
    skipped: List[str] = []

    today_open = _today_open(context)
    if today_open is None:
        skipped.append("gap_down_limit_up_arb")
    else:
        signals.append(
            gap_down_limit_up_signal(frame, today_open=today_open, code=code)
        )

    as_of = None
    if "date" in frame.columns and frame["date"].notna().any():
        raw = frame["date"].iloc[-1]
        as_of = raw.date().isoformat() if hasattr(raw, "date") else str(raw)[:10]

    rsrs_basis = "000300" if index_frame is not None else "self"

    try:
        summary = render_signal_summary(
            signals,
            report_language=report_language,
            as_of=as_of,
            rsrs_basis=rsrs_basis,
            rsrs_approx=bool(rsrs.metrics.get("approx_window")),
            skipped=skipped,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("[策略信号] 渲染失败: %s", exc)
        return None

    logger.info(
        "[策略信号] 已注入机械判定: code=%s signals=%d rsrs_basis=%s",
        code,
        len(signals),
        rsrs_basis,
    )
    return summary or None
