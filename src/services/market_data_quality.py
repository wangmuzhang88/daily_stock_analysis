# -*- coding: utf-8 -*-
"""行情数据质量四态检查（纯函数模块）。

对取回的日线行情做可解释的质量判定，返回 ``PASS`` / ``WARN`` / ``FAIL`` /
``SKIP`` 之一并附带原因：

- ``PASS``：所有可执行检查均通过。
- ``WARN``：数据可用但存在缺口或可疑值，例如行数不足、部分字段为空、
  交易日历内缺少交易日。
- ``FAIL``：数据不可用，例如空数据、关键字段缺失、价格/成交量为负或全零、
  返回日期超出请求区间、请求区间却只返回单日。
- ``SKIP``：存在无法验证的检查项，例如未提供交易日历、数据日期超出日历覆盖
  区间；无法验证时绝不默认 ``PASS``。

各检查项以列表形式注册，新增检查不影响其它检查；调用方也可传入自定义检查
列表。本模块不改变现有数据源 fallback、重试或分析口径。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence


class DataQualityStatus(str, Enum):
    """行情数据质量状态。"""

    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"
    SKIP = "SKIP"


@dataclass(frozen=True)
class DataQualityIssue:
    """单条质量检查结论。"""

    code: str
    status: DataQualityStatus
    message: str


@dataclass(frozen=True)
class DataQualityReport:
    """聚合后的行情数据质量报告。"""

    status: DataQualityStatus
    issues: tuple[DataQualityIssue, ...] = ()
    checked_rows: int = 0

    @property
    def reasons(self) -> tuple[str, ...]:
        """按检查顺序返回可读原因。"""

        return tuple(issue.message for issue in self.issues)

    @property
    def passed(self) -> bool:
        return self.status is DataQualityStatus.PASS

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "reasons": list(self.reasons),
            "checked_rows": self.checked_rows,
            "issues": [
                {
                    "code": issue.code,
                    "status": issue.status.value,
                    "message": issue.message,
                }
                for issue in self.issues
            ],
        }


@dataclass(frozen=True)
class DataQualityContext:
    """行情数据质量检查的请求上下文。

    ``expected_trading_dates`` 由调用方注入目标市场的交易日历；未提供时，跨日
    区间检查会返回 ``SKIP`` 而不是默认通过。
    """

    stock_code: str = ""
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    min_rows: int = 2
    required_fields: tuple[str, ...] = (
        "date",
        "open",
        "high",
        "low",
        "close",
        "volume",
    )
    expected_trading_dates: Optional[Sequence[date]] = None


DataQualityCheck = Callable[
    [tuple[Mapping[str, Any], ...], DataQualityContext],
    Iterable[DataQualityIssue],
]

_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "date": ("date", "trade_date", "datetime", "日期", "交易日期"),
    "open": ("open", "open_price", "开盘", "开盘价"),
    "high": ("high", "high_price", "最高", "最高价"),
    "low": ("low", "low_price", "最低", "最低价"),
    "close": ("close", "close_price", "收盘", "收盘价"),
    "volume": ("volume", "vol", "成交量", "成交量(股)"),
}

_PRICE_FIELDS = ("open", "high", "low", "close")


def check_empty_data(bars, context) -> list[DataQualityIssue]:
    return [] if bars else [
        _issue("empty_data", DataQualityStatus.FAIL, "行情数据为空")
    ]


def check_row_count(bars, context) -> list[DataQualityIssue]:
    if not bars or context.min_rows <= 0 or len(bars) >= context.min_rows:
        return []
    return [
        _issue(
            "insufficient_rows",
            DataQualityStatus.WARN,
            f"行情数据仅 {len(bars)} 行，少于期望的 {context.min_rows} 行",
        )
    ]


def check_required_fields(bars, context) -> list[DataQualityIssue]:
    if not bars:
        return []

    issues = []
    for field_name in context.required_fields:
        aliases = _FIELD_ALIASES.get(field_name, (field_name,))
        if not any(alias in row for row in bars for alias in aliases):
            issues.append(
                _issue(
                    f"missing_field:{field_name}",
                    DataQualityStatus.FAIL,
                    f"缺少关键字段: {field_name}",
                )
            )
            continue

        missing = sum(
            _is_missing(_field_value(row, field_name)) for row in bars
        )
        if missing == len(bars):
            issues.append(
                _issue(
                    f"empty_field:{field_name}",
                    DataQualityStatus.FAIL,
                    f"关键字段全部为空: {field_name}",
                )
            )
        elif missing:
            issues.append(
                _issue(
                    f"partial_field:{field_name}",
                    DataQualityStatus.WARN,
                    f"关键字段有 {missing}/{len(bars)} 行为空: {field_name}",
                )
            )
    return issues


def check_price_values(bars, context) -> list[DataQualityIssue]:
    if not bars:
        return []
    fields = [name for name in _PRICE_FIELDS if name in context.required_fields]
    return _numeric_issues(
        _collect_values(bars, fields),
        unparsable_code="price_unparsable",
        unparsable_message="价格字段没有可解析的数值",
        negative_code="negative_price",
        negative_message="存在 {count} 个负价格",
        zero_code="zero_price",
        zero_message="价格全部为 0",
        partial_zero_code="zero_price_partial",
        partial_zero_message="存在 {count} 个 0 价格",
    )


def check_volume_values(bars, context) -> list[DataQualityIssue]:
    if not bars or "volume" not in context.required_fields:
        return []
    return _numeric_issues(
        _collect_values(bars, ("volume",)),
        unparsable_code="volume_unparsable",
        unparsable_message="成交量字段没有可解析的数值",
        negative_code="negative_volume",
        negative_message="存在负成交量",
        zero_code="zero_volume",
        zero_message="成交量全部为 0",
    )


def check_date_values(bars, context) -> list[DataQualityIssue]:
    if not bars or "date" not in context.required_fields:
        return []
    if any(_row_date(row) for row in bars):
        return []
    return [
        _issue(
            "date_unparsable",
            DataQualityStatus.FAIL,
            "日期字段没有可解析的日期",
        )
    ]


def check_requested_range(bars, context) -> list[DataQualityIssue]:
    start, end = context.start_date, context.end_date
    if not bars or (start is None and end is None):
        return []
    if start is None or end is None:
        return [
            _issue(
                "request_range_incomplete",
                DataQualityStatus.SKIP,
                "请求区间只提供了开始或结束日期，无法验证返回值",
            )
        ]
    if start > end:
        return [
            _issue(
                "request_range_reversed",
                DataQualityStatus.SKIP,
                "请求区间开始日期晚于结束日期，无法验证返回值",
            )
        ]

    row_dates = _row_dates(bars)
    if not row_dates:
        return [
            _issue(
                "request_range_unverifiable",
                DataQualityStatus.SKIP,
                "返回日期不可解析，无法与请求区间比对",
            )
        ]

    issues = []
    outside = [item for item in row_dates if item < start or item > end]
    if outside:
        issues.append(
            _issue(
                "date_out_of_requested_range",
                DataQualityStatus.FAIL,
                f"有 {len(outside)} 条返回日期超出请求区间 {start}~{end}",
            )
        )

    distinct_dates = sorted(set(row_dates))
    if start != end and len(distinct_dates) == 1:
        issues.append(
            _issue(
                "single_day_for_range",
                DataQualityStatus.FAIL,
                f"请求区间 {start}~{end}，但仅返回 {distinct_dates[0]} 单日数据",
            )
        )

    expected = _expected_dates_in_range(context)
    if expected and (
        distinct_dates[0] > min(expected) or distinct_dates[-1] < max(expected)
    ):
        issues.append(
            _issue(
                "range_truncated",
                DataQualityStatus.WARN,
                f"返回数据未覆盖完整请求区间 {min(expected)}~{max(expected)}",
            )
        )
    return issues


def check_calendar_continuity(bars, context) -> list[DataQualityIssue]:
    row_dates = _row_dates(bars)
    if not row_dates:
        return []

    expected = context.expected_trading_dates
    if expected is None:
        if _is_multi_day_request(context):
            return [
                _issue(
                    "calendar_missing",
                    DataQualityStatus.SKIP,
                    "未提供交易日历，无法验证日期连续性",
                )
            ]
        return []

    expected_dates = [
        item for item in (_coerce_date(value) for value in expected) if item
    ]
    if not expected_dates:
        return [
            _issue(
                "calendar_empty",
                DataQualityStatus.SKIP,
                "交易日历覆盖区间为空，无法验证日期连续性",
            )
        ]

    expected_set = set(expected_dates)
    data_start, data_end = min(row_dates), max(row_dates)
    calendar_start, calendar_end = min(expected_set), max(expected_set)
    if data_start < calendar_start or data_end > calendar_end:
        return [
            _issue(
                "calendar_coverage_exceeded",
                DataQualityStatus.SKIP,
                "数据日期超出交易日历覆盖区间 "
                f"{calendar_start}~{calendar_end}，无法验证日期连续性",
            )
        ]

    issues = []
    duplicated = sorted(
        {item for item in row_dates if row_dates.count(item) > 1}
    )
    if duplicated:
        issues.append(
            _issue(
                "duplicate_dates",
                DataQualityStatus.WARN,
                f"存在 {len(duplicated)} 个重复日期",
            )
        )

    non_sessions = sorted(set(row_dates) - expected_set)
    if non_sessions:
        issues.append(
            _issue(
                "non_trading_dates",
                DataQualityStatus.WARN,
                f"存在 {len(non_sessions)} 个交易日历之外的日期",
            )
        )

    missing = sorted(
        {
            item
            for item in expected_set
            if data_start <= item <= data_end
        }
        - set(row_dates)
    )
    if missing:
        preview = ", ".join(str(item) for item in missing[:5])
        suffix = " ..." if len(missing) > 5 else ""
        issues.append(
            _issue(
                "missing_trading_dates",
                DataQualityStatus.WARN,
                f"交易日历内有 {len(missing)} 个交易日缺失: {preview}{suffix}",
            )
        )
    return issues


DEFAULT_CHECKS: tuple[DataQualityCheck, ...] = (
    check_empty_data,
    check_row_count,
    check_required_fields,
    check_price_values,
    check_volume_values,
    check_date_values,
    check_requested_range,
    check_calendar_continuity,
)


def check_market_data_quality(
    bars: Any,
    *,
    context: Optional[DataQualityContext] = None,
    checks: Optional[Sequence[DataQualityCheck]] = None,
) -> DataQualityReport:
    """对行情数据执行四态质量检查。

    ``bars`` 支持 ``pandas.DataFrame``、单条 ``Mapping`` 或 ``Mapping`` 序列。
    ``checks`` 为 ``None`` 时使用 ``DEFAULT_CHECKS``；传入自定义列表时只执行
    该列表，便于调用方按场景增删检查项。
    """

    records = _normalize_bars(bars)
    ctx = context or DataQualityContext()
    active_checks = DEFAULT_CHECKS if checks is None else tuple(checks)

    collected: list[DataQualityIssue] = []
    for check in active_checks:
        try:
            issues = tuple(check(records, ctx))
        except Exception as exc:  # 单项检查失败不能拖垮其它检查
            name = getattr(check, "__name__", type(check).__name__)
            collected.append(
                _issue(
                    f"check_exception:{name}",
                    DataQualityStatus.SKIP,
                    f"检查项 {name} 无法执行: {type(exc).__name__}: {exc}",
                )
            )
            continue
        collected.extend(issues)

    return DataQualityReport(
        status=_aggregate_status(collected),
        issues=tuple(collected),
        checked_rows=len(records),
    )


def _numeric_issues(
    values: list[float],
    *,
    unparsable_code: str,
    unparsable_message: str,
    negative_code: str,
    negative_message: str,
    zero_code: str,
    zero_message: str,
    partial_zero_code: Optional[str] = None,
    partial_zero_message: Optional[str] = None,
) -> list[DataQualityIssue]:
    """通用的数值字段非法值检查，供价格/成交量等字段复用。"""

    if not values:
        return [_issue(unparsable_code, DataQualityStatus.FAIL, unparsable_message)]

    issues = []
    negative_count = sum(value < 0 for value in values)
    if negative_count:
        issues.append(
            _issue(
                negative_code,
                DataQualityStatus.FAIL,
                negative_message.format(count=negative_count),
            )
        )

    zero_count = sum(value == 0 for value in values)
    if zero_count == len(values):
        issues.append(_issue(zero_code, DataQualityStatus.FAIL, zero_message))
    elif zero_count and partial_zero_code and partial_zero_message:
        issues.append(
            _issue(
                partial_zero_code,
                DataQualityStatus.WARN,
                partial_zero_message.format(count=zero_count),
            )
        )
    return issues


def _collect_values(
    bars: tuple[Mapping[str, Any], ...],
    fields: Sequence[str],
) -> list[float]:
    values = []
    for row in bars:
        for field_name in fields:
            value = _to_float(_field_value(row, field_name))
            if value is not None:
                values.append(value)
    return values


def _aggregate_status(issues: Sequence[DataQualityIssue]) -> DataQualityStatus:
    statuses = {issue.status for issue in issues}
    for candidate in (
        DataQualityStatus.FAIL,
        DataQualityStatus.WARN,
        DataQualityStatus.SKIP,
    ):
        if candidate in statuses:
            return candidate
    return DataQualityStatus.PASS


def _issue(code: str, status: DataQualityStatus, message: str) -> DataQualityIssue:
    return DataQualityIssue(code=code, status=status, message=message)


def _normalize_bars(bars: Any) -> tuple[Mapping[str, Any], ...]:
    if bars is None:
        return ()
    if hasattr(bars, "to_dict") and hasattr(bars, "columns"):
        try:
            records = bars.to_dict(orient="records")
        except TypeError:
            records = bars.to_dict("records")
    elif isinstance(bars, Mapping):
        records = [bars]
    else:
        try:
            records = list(bars)
        except TypeError:
            return ()
    return tuple(
        {str(key).strip().lower(): value for key, value in record.items()}
        for record in records
        if isinstance(record, Mapping)
    )


def _field_value(row: Mapping[str, Any], field_name: str) -> Any:
    for alias in _FIELD_ALIASES.get(field_name, (field_name,)):
        if alias in row and not _is_missing(row[alias]):
            return row[alias]
    return None


def _is_missing(value: Any) -> bool:
    if value is None or (isinstance(value, str) and not value.strip()):
        return True
    if isinstance(value, float):
        return math.isnan(value)
    if isinstance(value, Decimal):
        return not value.is_finite()
    return False


def _to_float(value: Any) -> Optional[float]:
    if _is_missing(value) or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
    elif isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip().replace(",", "")
        if text in {"-", "--"}:
            return None
        try:
            number = float(text)
        except (TypeError, ValueError):
            return None
    return None if math.isnan(number) or math.isinf(number) else number


def _row_dates(bars: tuple[Mapping[str, Any], ...]) -> list[date]:
    return [item for item in (_row_date(row) for row in bars) if item]


def _row_date(row: Mapping[str, Any]) -> Optional[date]:
    return _coerce_date(_field_value(row, "date"))


def _coerce_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        text = f"{value:08d}"
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            return None
    if isinstance(value, str):
        text = value.strip().replace("/", "-")
        if not text:
            return None
        if len(text) == 8 and text.isdigit():
            try:
                return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
            except ValueError:
                return None
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def _is_multi_day_request(context: DataQualityContext) -> bool:
    return (
        context.start_date is not None
        and context.end_date is not None
        and context.start_date != context.end_date
    )


def _expected_dates_in_range(context: DataQualityContext) -> list[date]:
    if not context.expected_trading_dates:
        return []
    if context.start_date is None or context.end_date is None:
        return []
    dates = {
        item
        for item in (_coerce_date(value) for value in context.expected_trading_dates)
        if item is not None
        and context.start_date <= item <= context.end_date
    }
    return sorted(dates)


__all__ = [
    "DEFAULT_CHECKS",
    "DataQualityCheck",
    "DataQualityContext",
    "DataQualityIssue",
    "DataQualityReport",
    "DataQualityStatus",
    "check_calendar_continuity",
    "check_date_values",
    "check_empty_data",
    "check_market_data_quality",
    "check_price_values",
    "check_requested_range",
    "check_required_fields",
    "check_row_count",
    "check_volume_values",
]
