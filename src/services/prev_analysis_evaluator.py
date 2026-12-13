# -*- coding: utf-8 -*-
"""前次分析复盘评估。

评估对象是「上一份已落库报告」，比较它给出的方向、价位与目标在随后
最多 5 个交易日内的实际表现，输出可信度分数、档位与扣分原因。

设计约束：
- 规则确定性计算，不调用 LLM，不重跑分析；
- 只读取已落库报告与 StockDaily 日线，不新增外部数据请求；
- 任一环节缺失或异常都 fail-open，返回空字典，不影响报告主流程。
"""

from __future__ import annotations

import logging
import os
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

from src.repositories.stock_repo import StockRepository
from src.utils.data_processing import parse_json_field


logger = logging.getLogger(__name__)

EVAL_WINDOW_TRADE_DAYS = 5
EVAL_LOOKBACK_DAYS = 30
RECENT_EVALUATION_LIMIT = 10
NEUTRAL_BAND_PCT = 2.0

MARKET_REVIEW_REPORT_TYPE = "market_review"
HIGH_SCORE_THRESHOLD = 75
MEDIUM_SCORE_THRESHOLD = 50

DIRECTION_WEIGHT = 40
PRICE_WEIGHT = 35
TARGET_WEIGHT = 25
IDEAL_BUY_POINTS = 10
TAKE_PROFIT_POINTS = 15
STOP_LOSS_PENALTY = 10

PREFERRED_MARKET_INDICES = ("上证指数", "深证成指", "创业板指")
EXCLUDED_MARKET_INDICES = frozenset({"VIX", "^VIX"})


def build_prev_analysis_evaluation(
    *,
    db: Any,
    code: str,
    report_type: str,
    current_query_id: str,
    current_payload: Optional[Dict[str, Any]] = None,
    stock_repo: Optional[StockRepository] = None,
    region: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """返回 ``{"prev_evaluation": {...}, "recent_evaluations": [...]}``。

    没有可评估的上一份报告、或窗口内没有前向行情时返回 ``{}``。
    """
    try:
        repo = stock_repo or StockRepository(db)
        previous = _find_previous_record(
            db,
            code=code,
            report_type=report_type,
            current_query_id=current_query_id,
            region=region,
        )
        if previous is None:
            return {}

        report_date = _record_date(previous)
        if report_date is None:
            return {}

        previous_payload = parse_json_field(getattr(previous, "raw_result", None))
        if not isinstance(previous_payload, dict):
            previous_payload = {}
        previous_snapshot = parse_json_field(getattr(previous, "context_snapshot", None))
        if not isinstance(previous_snapshot, dict):
            previous_snapshot = {}

        if report_type == MARKET_REVIEW_REPORT_TYPE:
            market_payload = previous_snapshot.get("market_review_payload")
            if not isinstance(market_payload, dict):
                market_payload = {}
            evaluation = _evaluate_market_review(
                previous_payload=market_payload,
                current_payload=current_payload or {},
                report_date=report_date,
                repo=repo,
                region=region,
            )
        else:
            evaluation = _evaluate_stock(
                previous_payload=previous_payload,
                report_date=report_date,
                previous=previous,
                repo=repo,
            )
        if evaluation is None:
            return {}

        evaluated_at = (now or datetime.now()).isoformat(timespec="seconds")
        evaluation["report_id"] = int(getattr(previous, "id", 0) or 0)
        evaluation["report_date"] = report_date.isoformat()
        evaluation["evaluated_at"] = evaluated_at

        return {
            "prev_evaluation": evaluation,
            "recent_evaluations": _merge_recent(
                previous_snapshot.get("recent_evaluations"),
                evaluation,
            ),
        }
    except Exception as exc:  # fail-open：评估失败不得影响报告主流程
        logger.warning(
            "前次分析复盘评估失败（fail-open）: code=%s report_type=%s err=%s",
            code,
            report_type,
            exc,
        )
        return {}


PREV_REPORT_CONTEXT_DAYS = 7
PREV_REPORT_CONTEXT_DAYS_ENV = "PREV_REPORT_CONTEXT_MAX_DAYS"
PREV_REPORT_CONTEXT_SUMMARY_LIMIT = 220


def prev_report_context_enabled() -> bool:
    """当天报告是否引用上一份报告作为评分参考（默认开启）。"""

    raw = (os.getenv("PREV_REPORT_CONTEXT_ENABLED") or "").strip().lower()
    if not raw:
        return True
    return raw not in {"0", "false", "no", "off"}


def prev_report_context_days() -> int:
    """上一份报告的有效回看窗口（天），可用 ``PREV_REPORT_CONTEXT_MAX_DAYS`` 覆盖。

    非法值（非整数、≤0、>365）回退默认 7 天并告警，不阻断报告生成。
    """

    raw = (os.getenv(PREV_REPORT_CONTEXT_DAYS_ENV) or "").strip()
    if not raw:
        return PREV_REPORT_CONTEXT_DAYS
    try:
        days = int(raw)
    except ValueError:
        logger.warning(
            "%s=%r 不是整数，回退默认 %d 天", PREV_REPORT_CONTEXT_DAYS_ENV, raw, PREV_REPORT_CONTEXT_DAYS
        )
        return PREV_REPORT_CONTEXT_DAYS
    if days < 1 or days > 365:
        logger.warning(
            "%s=%d 超出 1-365 天范围，回退默认 %d 天", PREV_REPORT_CONTEXT_DAYS_ENV, days, PREV_REPORT_CONTEXT_DAYS
        )
        return PREV_REPORT_CONTEXT_DAYS
    return days


def build_previous_report_context(
    *,
    db: Any,
    code: str,
    current_query_id: str,
    current_price: Optional[float] = None,
    report_language: str = "zh",
    now: Optional[datetime] = None,
) -> Optional[str]:
    """把上一份同标的报告压成 prompt 段落，作为当天评分的参考依据之一。

    - 只读取已落库报告，不发起外部请求；
    - 超出 ``PREV_REPORT_CONTEXT_DAYS`` 的报告不注入，避免用陈旧结论约束当天判断；
    - 任一环节异常都 fail-open 返回 ``None``，不影响报告主流程。
    """

    if not prev_report_context_enabled():
        return None
    try:
        previous = _find_previous_record(
            db,
            code=code,
            report_type="stock",
            current_query_id=current_query_id,
            region=None,
        )
        if previous is None:
            return None
        created_at = getattr(previous, "created_at", None)
        reference_now = now or datetime.now()
        if isinstance(created_at, datetime):
            age_days = (reference_now - created_at).days
            if age_days > prev_report_context_days():
                return None
            age_text = f"{age_days} 天前" if report_language == "zh" else f"{age_days}d ago"
        else:
            age_text = "-"

        payload = parse_json_field(getattr(previous, "raw_result", None))
        if not isinstance(payload, dict):
            payload = {}

        advice = _first_text(
            getattr(previous, "operation_advice", None),
            payload.get("operation_advice"),
        )
        score = getattr(previous, "sentiment_score", None)
        if score is None:
            score = payload.get("sentiment_score")
        trend = _first_text(
            getattr(previous, "trend_prediction", None),
            payload.get("trend_prediction"),
        )
        summary = _first_text(
            getattr(previous, "analysis_summary", None),
            payload.get("analysis_summary"),
        )
        if summary:
            summary = summary.replace("\n", " ").strip()[:PREV_REPORT_CONTEXT_SUMMARY_LIMIT]
        if not advice and not summary:
            return None

        ideal_buy = _first_value(getattr(previous, "ideal_buy", None), payload.get("ideal_buy"))
        stop_loss = _first_value(getattr(previous, "stop_loss", None), payload.get("stop_loss"))
        take_profit = _first_value(getattr(previous, "take_profit", None), payload.get("take_profit"))
        prev_price = _first_value(payload.get("current_price"))

        move_text = ""
        if current_price and prev_price and float(prev_price) > 0:
            pct = (float(current_price) - float(prev_price)) / float(prev_price) * 100
            move_text = f"{float(prev_price):.3f} → {float(current_price):.3f}（{pct:+.2f}%）"

        if report_language == "zh":
            lines = [
                "## 上一份分析报告（评分参考）",
                f"- 报告时间：{created_at.strftime('%Y-%m-%d %H:%M') if isinstance(created_at, datetime) else '-'}（{age_text}）",
                f"- 上次结论：{advice or '未知'}（评分 {score if score is not None else '未知'}，趋势 {trend or '未知'}）",
                "- 上次价位："
                f"买入 {_fmt_level(ideal_buy)} / 止损 {_fmt_level(stop_loss)} / 目标 {_fmt_level(take_profit)}",
            ]
            if summary:
                lines.append(f"- 上次摘要：{summary}")
            if move_text:
                lines.append(f"- 上次报告后价格变化：{move_text}")
            lines.extend(
                [
                    "",
                    "评分要求（必须遵守）：",
                    "1. 今天的 operation_advice 与 sentiment_score 要体现与上一份报告的延续性；",
                    "2. 维持同一结论时，用一句话说明「维持理由」，不得只重复上次观点；",
                    "3. 若方向反转（如观望→买入/卖出），必须列出触发反转的具体新信号；",
                    "4. 若上次的止损/目标已被走势验证，必须在 analysis_summary 中点明并据此修正评分；",
                    "5. 上一份报告缺失或明显失效时忽略本节，按当日独立判断。",
                ]
            )
        elif report_language == "ko":
            lines = _prev_report_lines_en(
                created_at=created_at,
                advice=advice,
                score=score,
                trend=trend,
                summary=summary,
                ideal_buy=ideal_buy,
                stop_loss=stop_loss,
                take_profit=take_profit,
                move_text=move_text,
                age_text=age_text,
            )
        else:
            lines = _prev_report_lines_en(
                created_at=created_at,
                advice=advice,
                score=score,
                trend=trend,
                summary=summary,
                ideal_buy=ideal_buy,
                stop_loss=stop_loss,
                take_profit=take_profit,
                move_text=move_text,
                age_text=age_text,
            )
        block = "\n".join(lines) + "\n"
        logger.info("已注入上一份报告作为评分参考: code=%s", code)
        return block
    except Exception as exc:  # fail-open：历史报告只做参考，不能拖垮主流程
        logger.warning(
            "上一份报告上下文构建失败（fail-open）: code=%s err=%s", code, exc
        )
        return None


def _prev_report_lines_en(
    *,
    created_at: Any,
    advice: Optional[str],
    score: Any,
    trend: Optional[str],
    summary: Optional[str],
    ideal_buy: Any,
    stop_loss: Any,
    take_profit: Any,
    move_text: str,
    age_text: str,
) -> List[str]:
    lines = [
        "## Previous Analysis Report (scoring reference)",
        f"- Reported at: {created_at.strftime('%Y-%m-%d %H:%M') if isinstance(created_at, datetime) else '-'} ({age_text})",
        f"- Previous call: {advice or 'unknown'} (score {score if score is not None else 'unknown'}, trend {trend or 'unknown'})",
        "- Previous levels: "
        f"buy {_fmt_level(ideal_buy)} / stop {_fmt_level(stop_loss)} / target {_fmt_level(take_profit)}",
    ]
    if summary:
        lines.append(f"- Previous summary: {summary}")
    if move_text:
        lines.append(f"- Price change since that report: {move_text}")
    lines.extend(
        [
            "",
            "Scoring requirements (mandatory):",
            "1. Today's operation_advice and sentiment_score must stay continuous with the previous report;",
            "2. When keeping the same call, state the reason for keeping it in one sentence;",
            "3. When reversing direction, list the concrete new signals that triggered the reversal;",
            "4. When the previous stop/target has been validated by price action, call it out in analysis_summary and adjust the score;",
            "5. Ignore this section when the previous report is missing or clearly stale and judge independently.",
        ]
    )
    return lines


def _first_text(*candidates: Any) -> str:
    for value in candidates:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _first_value(*candidates: Any) -> Any:
    for value in candidates:
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        return value
    return None


def _fmt_level(value: Any) -> str:
    if value is None:
        return "未知"
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)


def _find_previous_record(
    db: Any,
    *,
    code: str,
    report_type: str,
    current_query_id: str,
    region: Optional[str],
) -> Optional[Any]:
    records = db.get_analysis_history(
        code=code,
        days=EVAL_LOOKBACK_DAYS,
        limit=20,
    )
    for record in records or []:
        if getattr(record, "query_id", None) == current_query_id:
            continue
        record_type = getattr(record, "report_type", None)
        if report_type == MARKET_REVIEW_REPORT_TYPE:
            if record_type != MARKET_REVIEW_REPORT_TYPE:
                continue
        elif record_type == MARKET_REVIEW_REPORT_TYPE:
            # 个股分析的 report_type 会随分析模式变化（simple/full/index），
            # 评估只关心“上一份同标的报告”，不限定分析模式。
            continue
        if region is not None:
            snapshot = parse_json_field(getattr(record, "context_snapshot", None))
            if not isinstance(snapshot, dict):
                continue
            if str(snapshot.get("market_review_region") or "") != region:
                continue
        return record
    return None


def _evaluate_stock(
    *,
    previous_payload: Dict[str, Any],
    report_date: date,
    previous: Any,
    repo: StockRepository,
) -> Optional[Dict[str, Any]]:
    code = str(getattr(previous, "code", "") or "").strip()
    if not code:
        return None

    expected = _stock_direction(previous_payload)
    if expected is None:
        return None

    bars = _load_forward_bars(repo, code, report_date)
    start_close = _start_close(repo, code, report_date)
    if not bars or start_close is None or start_close <= 0:
        return None

    high_values = [bar["high"] for bar in bars if bar["high"] is not None]
    low_values = [bar["low"] for bar in bars if bar["low"] is not None]
    max_high = max(high_values) if high_values else None
    min_low = min(low_values) if low_values else None
    last_close = bars[-1]["close"]
    if last_close is None:
        return None

    direction_hit = _direction_hit(expected, start_close, last_close)

    ideal_buy = _sniper_level(previous_payload, "ideal_buy")
    take_profit = _sniper_level(previous_payload, "take_profit")
    stop_loss = _sniper_level(previous_payload, "stop_loss")

    ideal_buy_hit = (
        max_high >= ideal_buy if ideal_buy is not None and max_high is not None else None
    )
    take_profit_hit = (
        max_high >= take_profit if take_profit is not None and max_high is not None else None
    )
    stop_loss_breached = (
        min_low <= stop_loss if stop_loss is not None and min_low is not None else None
    )

    expected_pct: Optional[float] = None
    if ideal_buy and take_profit and take_profit > ideal_buy:
        expected_pct = (take_profit - ideal_buy) / ideal_buy * 100
    actual_pct = (
        (max_high - start_close) / start_close * 100
        if max_high is not None and start_close > 0
        else None
    )
    progress: Optional[float] = None
    if expected_pct and expected_pct > 0 and actual_pct is not None:
        progress = _clamp(actual_pct / expected_pct, 0.0, 1.0)

    has_price_plan = ideal_buy is not None or take_profit is not None
    if has_price_plan:
        basis = "full"
        score = DIRECTION_WEIGHT if direction_hit else 0.0
        price_score = 0.0
        if ideal_buy_hit:
            price_score += IDEAL_BUY_POINTS
        if take_profit_hit:
            price_score += TAKE_PROFIT_POINTS
        if stop_loss_breached:
            price_score -= STOP_LOSS_PENALTY
        score += _clamp(price_score, 0.0, float(PRICE_WEIGHT))
        if progress is not None:
            score += progress * TARGET_WEIGHT
    else:
        basis = "direction_only"
        score = 100.0 if direction_hit else 0.0

    score = int(_clamp(round(score), 0, 100))

    penalties: List[str] = []
    if not direction_hit:
        penalties.append("方向未命中")
    if ideal_buy_hit is False:
        penalties.append("未触及理想买点")
    if take_profit_hit is False:
        penalties.append("未达目标价")
    if stop_loss_breached:
        penalties.append("击穿止损位")

    return {
        "scope": "stock",
        "score": score,
        "level": _score_level(score),
        "basis": basis,
        "direction": {
            "expected": expected,
            "hit": direction_hit,
            "detail": [
                {
                    "name": str(getattr(previous, "name", "") or code),
                    "expected": expected,
                    "change_pct": round((last_close - start_close) / start_close * 100, 2),
                    "hit": direction_hit,
                }
            ],
        },
        "price": {
            "ideal_buy": ideal_buy,
            "ideal_buy_hit": ideal_buy_hit,
            "take_profit": take_profit,
            "take_profit_hit": take_profit_hit,
            "stop_loss": stop_loss,
            "stop_loss_breached": stop_loss_breached,
        },
        "target": {
            "expected_pct": round(expected_pct, 2) if expected_pct is not None else None,
            "actual_pct": round(actual_pct, 2) if actual_pct is not None else None,
            "progress": round(progress, 4) if progress is not None else None,
        },
        "window": {
            "start": bars[0]["date"].isoformat() if bars[0]["date"] else None,
            "end": bars[-1]["date"].isoformat() if bars[-1]["date"] else None,
            "trade_days": len(bars),
        },
        "penalties": penalties,
    }


def _evaluate_market_review(
    *,
    previous_payload: Dict[str, Any],
    current_payload: Dict[str, Any],
    report_date: date,
    repo: StockRepository,
    region: Optional[str],
) -> Optional[Dict[str, Any]]:
    stance = _market_stance(previous_payload)
    if stance is None:
        return None

    scoped_previous = _resolve_region_payload(previous_payload, region)
    scoped_current = _resolve_region_payload(current_payload, region)
    previous_indices = scoped_previous.get("indices")
    if not isinstance(previous_indices, list) or not previous_indices:
        return None
    current_index_values = _index_value_map(scoped_current.get("indices"))

    details: List[Dict[str, Any]] = []
    sources: List[str] = []
    window_start: Optional[date] = None
    window_end: Optional[date] = None
    trade_days = 0

    for item in _select_market_indices(previous_indices):
        index_code = str(item.get("code") or "").strip()
        index_name = str(item.get("name") or index_code).strip()
        start_value = _safe_float(item.get("current"))
        if not index_code or start_value is None or start_value <= 0:
            continue

        end_value, days, first_date, last_date, source = _market_index_end(
            repo,
            index_code=index_code,
            report_date=report_date,
            current_index_values=current_index_values,
        )
        if end_value is None:
            continue

        sources.append(source)
        change_pct = (end_value - start_value) / start_value * 100
        hit = _direction_hit(stance, start_value, end_value)
        details.append(
            {
                "name": index_name,
                "expected": stance,
                "change_pct": round(change_pct, 2),
                "hit": hit,
            }
        )
        if first_date is not None and (window_start is None or first_date < window_start):
            window_start = first_date
        if last_date is not None and (window_end is None or last_date > window_end):
            window_end = last_date
        trade_days = max(trade_days, days)

    if not details:
        return None

    # 两次复盘之间没有新的行情快照（例如周末重复生成）时，指数数值完全不变，
    # 此时不应把“0% 变动”判成方向未命中，直接视为暂无可评估数据。
    if all(source == "snapshot" for source in sources) and all(
        detail["change_pct"] == 0 for detail in details
    ):
        return None

    hit_count = sum(1 for detail in details if detail["hit"])
    score = int(round(hit_count / len(details) * 100))
    majority_hit = hit_count >= (len(details) + 1) // 2

    return {
        "scope": "market_review",
        "score": _clamp(score, 0, 100),
        "level": _score_level(score),
        "basis": "direction_only",
        "direction": {
            "expected": stance,
            "hit": majority_hit,
            "detail": details,
        },
        "price": {
            "ideal_buy": None,
            "ideal_buy_hit": None,
            "take_profit": None,
            "take_profit_hit": None,
            "stop_loss": None,
            "stop_loss_breached": None,
        },
        "target": {"expected_pct": None, "actual_pct": None, "progress": None},
        "window": {
            "start": window_start.isoformat() if window_start else None,
            "end": window_end.isoformat() if window_end else None,
            "trade_days": trade_days,
        },
        "penalties": [] if majority_hit else ["方向未命中"],
    }


def _stock_direction(payload: Dict[str, Any]) -> Optional[str]:
    action = str(payload.get("action") or "").strip().lower()
    if action in {"buy", "add"}:
        return "up"
    if action in {"reduce", "sell", "avoid"}:
        return "down"
    if action == "hold":
        return "not_down"
    if action in {"watch", "alert"}:
        return "not_up"

    dashboard = payload.get("dashboard")
    if isinstance(dashboard, dict):
        core = dashboard.get("core_conclusion")
        if isinstance(core, dict):
            action = str(core.get("signal_type") or "").strip().lower()
            if action in {"buy", "add"}:
                return "up"
            if action in {"reduce", "sell", "avoid"}:
                return "down"
            if action == "hold":
                return "not_down"

    text = " ".join(
        str(payload.get(key) or "")
        for key in ("operation_advice", "trend_prediction")
    ).lower()
    if any(keyword in text for keyword in ("卖出", "减仓", "回避", "sell", "reduce", "avoid")):
        return "down"
    if any(keyword in text for keyword in ("买入", "加仓", "建仓", "buy", "add")):
        return "up"
    if any(keyword in text for keyword in ("持有", "观望", "hold", "watch")):
        return "not_down"
    return None


def _sniper_level(payload: Dict[str, Any], key: str) -> Optional[float]:
    candidates: List[Any] = [payload.get(key)]
    dashboard = payload.get("dashboard")
    if isinstance(dashboard, dict):
        battle_plan = dashboard.get("battle_plan")
        if isinstance(battle_plan, dict):
            sniper_points = battle_plan.get("sniper_points")
            if isinstance(sniper_points, dict):
                candidates.append(sniper_points.get(key))
    for candidate in candidates:
        value = _safe_float(candidate)
        if value is not None and value > 0:
            return value
    return None


def _market_stance(payload: Dict[str, Any]) -> Optional[str]:
    market_light = payload.get("market_light")
    if not isinstance(market_light, dict):
        return None
    status = str(market_light.get("status") or "").strip().lower()
    if status == "green":
        return "up"
    if status == "red":
        return "down"
    if status == "yellow":
        return "neutral"
    return None


def _resolve_region_payload(payload: Dict[str, Any], region: Optional[str]) -> Dict[str, Any]:
    markets = payload.get("markets")
    if isinstance(markets, dict):
        if region and isinstance(markets.get(region), dict):
            return markets[region]
        for value in markets.values():
            if isinstance(value, dict):
                return value
    return payload


def _index_value_map(indices: Any) -> Dict[str, float]:
    values: Dict[str, float] = {}
    if not isinstance(indices, list):
        return values
    for item in indices:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "").strip()
        value = _safe_float(item.get("current"))
        if code and value is not None:
            values[code] = value
            values[code.lower()] = value
    return values


def _select_market_indices(indices: List[Any]) -> List[Dict[str, Any]]:
    normalized = [
        item
        for item in indices
        if isinstance(item, dict)
        and str(item.get("code") or "").upper() not in EXCLUDED_MARKET_INDICES
    ]
    selected: List[Dict[str, Any]] = []
    for preferred in PREFERRED_MARKET_INDICES:
        for item in normalized:
            if item in selected:
                continue
            if preferred in str(item.get("name") or ""):
                selected.append(item)
                break
    for item in normalized:
        if len(selected) >= 3:
            break
        if item not in selected:
            selected.append(item)
    return selected[:3]


def _market_index_end(
    repo: StockRepository,
    *,
    index_code: str,
    report_date: date,
    current_index_values: Dict[str, float],
) -> Tuple[Optional[float], int, Optional[date], Optional[date], str]:
    for candidate in _index_code_candidates(index_code):
        bars = _bars_from_records(
            repo.get_forward_bars(
                code=candidate,
                analysis_date=report_date,
                eval_window_days=EVAL_WINDOW_TRADE_DAYS,
            )
        )
        if bars and bars[-1]["close"] is not None:
            return bars[-1]["close"], len(bars), bars[0]["date"], bars[-1]["date"], "db"

    current_value = current_index_values.get(index_code) or current_index_values.get(
        index_code.lower()
    )
    if current_value is not None and current_value > 0:
        return current_value, 1, None, None, "snapshot"
    return None, 0, None, None, "none"


def _load_forward_bars(repo: StockRepository, code: str, report_date: date) -> List[Dict[str, Any]]:
    for candidate in _code_candidates(code):
        bars = _bars_from_records(
            repo.get_forward_bars(
                code=candidate,
                analysis_date=report_date,
                eval_window_days=EVAL_WINDOW_TRADE_DAYS,
            )
        )
        if bars:
            return bars
    return []


def _start_close(repo: StockRepository, code: str, report_date: date) -> Optional[float]:
    for candidate in _code_candidates(code):
        start_bar = repo.get_start_daily(code=candidate, analysis_date=report_date)
        close = _safe_float(getattr(start_bar, "close", None))
        if close is not None and close > 0:
            return close
    return None


def _bars_from_records(rows: Any) -> List[Dict[str, Any]]:
    bars: List[Dict[str, Any]] = []
    for row in rows or []:
        close = _safe_float(getattr(row, "close", None))
        bar_date = _safe_date(getattr(row, "date", None))
        if close is None or bar_date is None:
            continue
        bars.append(
            {
                "date": bar_date,
                "open": _safe_float(getattr(row, "open", None)),
                "high": _safe_float(getattr(row, "high", None)),
                "low": _safe_float(getattr(row, "low", None)),
                "close": close,
            }
        )
    return bars


def _direction_hit(expected: str, start: float, end: float) -> bool:
    if expected == "up":
        return end > start
    if expected == "down":
        return end < start
    if expected == "not_down":
        return end >= start * (1 - NEUTRAL_BAND_PCT / 100)
    if expected == "not_up":
        return end <= start * (1 + NEUTRAL_BAND_PCT / 100)
    if expected == "neutral":
        return abs(end / start - 1) * 100 <= NEUTRAL_BAND_PCT
    return False


def _merge_recent(existing: Any, evaluation: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    if isinstance(existing, list):
        for item in existing:
            if isinstance(item, dict):
                items.append(dict(item))

    report_id = evaluation.get("report_id")
    entry = {
        "report_id": report_id,
        "report_date": evaluation.get("report_date"),
        "score": evaluation.get("score"),
        "direction_hit": (evaluation.get("direction") or {}).get("hit"),
        "evaluated_at": evaluation.get("evaluated_at"),
    }
    merged = [entry]
    for item in items:
        if report_id is not None and item.get("report_id") == report_id:
            continue
        merged.append(item)
    return merged[:RECENT_EVALUATION_LIMIT]


def _score_level(score: int) -> str:
    if score >= HIGH_SCORE_THRESHOLD:
        return "high"
    if score >= MEDIUM_SCORE_THRESHOLD:
        return "medium"
    return "low"


def _record_date(record: Any) -> Optional[date]:
    created_at = getattr(record, "created_at", None)
    if isinstance(created_at, datetime):
        return created_at.date()
    if isinstance(created_at, date):
        return created_at
    if isinstance(created_at, str):
        try:
            return date.fromisoformat(created_at[:10])
        except ValueError:
            return None
    return None


def _safe_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _safe_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _code_candidates(code: str) -> List[str]:
    text = str(code or "").strip()
    if not text:
        return []
    candidates = [text]
    upper = text.upper()
    for suffix in (".SH", ".SZ", ".BJ", ".HK"):
        if upper.endswith(suffix):
            candidates.append(text[: -len(suffix)])
            break
    return list(dict.fromkeys(candidates))


def _index_code_candidates(code: str) -> List[str]:
    text = str(code or "").strip()
    if not text:
        return []
    lower = text.lower()
    candidates = [text]
    if lower.startswith("sh") and len(text) > 2:
        candidates.extend([f"{text[2:]}.SH", f"{text[2:]}.sh"])
    elif lower.startswith("sz") and len(text) > 2:
        candidates.extend([f"{text[2:]}.SZ", f"{text[2:]}.sz"])
    upper = text.upper()
    if upper.endswith(".SH"):
        candidates.extend([f"sh{text[:-3]}", text[:-3]])
    elif upper.endswith(".SZ"):
        candidates.extend([f"sz{text[:-3]}", text[:-3]])
    return list(dict.fromkeys(candidates))
