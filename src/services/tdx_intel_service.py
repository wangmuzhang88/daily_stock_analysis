# -*- coding: utf-8 -*-
"""
===================================
通达信（TDX）资讯补充服务
===================================

在个股新闻上下文（``news_context``）之后追加一段通达信资讯摘要，
用于补强报告里的「消息面」依据；同时向上下文快照提供结构化数据，
供报告页只读卡片展示。

- 覆盖范围：A 股、港股（通达信问小达资讯接口不支持美股）。
- 可选能力：由 ``TDX_INTEL_ENABLED`` + ``TDX_API_KEY`` 共同控制，
  未配置时 ``is_available`` 为 ``False``，不产生任何网络请求。
- 取数失败一律返回空值 / ``None``，由调用方跳过拼接与展示，
  绝不用占位内容顶替。

数据来源：``data_provider/tdx_mcp_client.py``。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from data_provider.tdx_mcp_client import (
    DEFAULT_ENDPOINT,
    DEFAULT_TIMEOUT_SECONDS,
    TdxMcpClient,
    TdxMcpError,
    default_date_window,
)
from src.config import get_config

logger = logging.getLogger(__name__)

_SECTION_TITLE = "【通达信资讯补充】"
_MAX_CONTEXT_CHARS = 1600
_MAX_SUMMARY_CHARS = 120
_MAX_PAYLOAD_SUMMARY_CHARS = 240
_MAX_TITLE_CHARS = 120
_MAX_SOURCE_CHARS = 40
_SUPPORTED_MARKETS = frozenset({"cn", "hk"})
PAYLOAD_SCHEMA_VERSION = "tdx-intel-v1"
PAYLOAD_SOURCE = "通达信"


def _compact(value: Any, limit: int = _MAX_SUMMARY_CHARS) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def _digits(raw: str) -> str:
    """通达信只接受纯数字代码（600519 / 00700）。"""
    return re.sub(r"\D", "", raw or "")


def _short_time(value: Any) -> str:
    """把 ``2026-11-27 18:14:41`` 压成 ``11-27 18:14``，压缩上下文长度。"""
    text = str(value or "").strip()
    match = re.match(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})", text)
    if match:
        return f"{match.group(2)}-{match.group(3)} {match.group(4)}:{match.group(5)}"
    return text[:16]


def _safe_url(value: Any) -> str:
    text = str(value or "").strip()
    if text.startswith("http://") or text.startswith("https://"):
        return text
    return ""


class TdxIntelService:
    """把通达信资讯结果格式化进个股新闻上下文的轻量服务。"""

    def __init__(self, config: Optional[Any] = None) -> None:
        self.config = config or get_config()
        self._client: Optional[TdxMcpClient] = None

        if not getattr(self.config, "tdx_intel_enabled", False):
            return

        api_key = getattr(self.config, "tdx_api_key", None)
        if not api_key:
            logger.info("通达信资讯补充已启用但未配置 TDX_API_KEY，已跳过")
            return

        self._client = TdxMcpClient(
            api_key=api_key,
            endpoint=getattr(self.config, "tdx_mcp_url", DEFAULT_ENDPOINT),
            timeout=getattr(self.config, "tdx_intel_timeout_seconds", DEFAULT_TIMEOUT_SECONDS),
        )

    @property
    def is_available(self) -> bool:
        return self._client is not None and self._client.is_available

    def close(self) -> None:
        if self._client is not None:
            self._client.close()

    def build_payload(
        self,
        *,
        code: str,
        name: str,
        market: str = "cn",
        days: int = 7,
    ) -> Optional[Dict[str, Any]]:
        """返回可直接落盘 / 出参的结构化资讯；无数据或失败时返回 ``None``。"""
        if not self.is_available:
            return None
        if (market or "").lower() not in _SUPPORTED_MARKETS:
            return None
        if not name:
            return None

        max_items = int(getattr(self.config, "tdx_intel_max_items", 5) or 5)
        begin_date, end_date = default_date_window(days)
        symbol = _digits(code) or None

        try:
            news = self._client.query_news(
                name=name,
                symbol=symbol,
                begin_date=begin_date,
                end_date=end_date,
                limit=max_items,
            )
        except TdxMcpError as exc:
            logger.warning("通达信新闻查询失败 code=%s: %s", code, exc)
            news = []

        try:
            reports = self._client.query_reports(
                name=name,
                symbol=symbol,
                begin_date=begin_date,
                end_date=end_date,
                limit=max_items,
            )
        except TdxMcpError as exc:
            logger.warning("通达信研报查询失败 code=%s: %s", code, exc)
            reports = []

        news_items = self._normalize_records(news)
        report_items = self._normalize_records(reports)
        if not news_items and not report_items:
            logger.info("通达信资讯无命中 code=%s name=%s", code, name)
            return None

        return {
            "schema_version": PAYLOAD_SCHEMA_VERSION,
            "source": PAYLOAD_SOURCE,
            "market": (market or "").lower(),
            "window": {
                "days": int(days),
                "begin_date": begin_date,
                "end_date": end_date,
            },
            "news": news_items,
            "reports": report_items,
        }

    def build_context(
        self,
        *,
        code: str,
        name: str,
        market: str = "cn",
        days: int = 7,
    ) -> str:
        """返回可直接拼进 ``news_context`` 的文本；无数据或失败时返回空串。"""
        payload = self.build_payload(code=code, name=name, market=market, days=days)
        return self.render_context(payload) if payload else ""

    @staticmethod
    def _normalize_records(records: Any) -> List[Dict[str, str]]:
        """统一字段名并剔除无标题记录，保留中文原键兼容。"""
        items: List[Dict[str, str]] = []
        if not isinstance(records, list):
            return items
        for record in records:
            if not isinstance(record, dict):
                continue
            title = _compact(record.get("title") or record.get("标题"), _MAX_TITLE_CHARS)
            if not title:
                continue
            items.append(
                {
                    "title": title,
                    "published_at": str(
                        record.get("published_at") or record.get("时间") or ""
                    ).strip(),
                    "source": _compact(
                        record.get("source") or record.get("来源"), _MAX_SOURCE_CHARS
                    ),
                    "summary": _compact(
                        record.get("summary") or record.get("摘要"),
                        _MAX_PAYLOAD_SUMMARY_CHARS,
                    ),
                    "url": _safe_url(record.get("url") or record.get("链接")),
                }
            )
        return items

    @classmethod
    def render_context(cls, payload: Any) -> str:
        """把结构化资讯渲染成注入 ``news_context`` 的文本。"""
        if not isinstance(payload, dict):
            return ""

        sections: List[str] = []
        for key, label in (("news", "近期新闻"), ("reports", "券商研报")):
            rendered = cls._render_section(label, payload.get(key))
            if rendered:
                sections.append(rendered)
        if not sections:
            return ""

        window = payload.get("window")
        begin_date = ""
        end_date = ""
        if isinstance(window, dict):
            begin_date = str(window.get("begin_date") or "")
            end_date = str(window.get("end_date") or "")
        header = f"{_SECTION_TITLE}（{begin_date}~{end_date}，来源：{PAYLOAD_SOURCE}）"
        context = "\n".join([header, *sections])
        if len(context) > _MAX_CONTEXT_CHARS:
            context = context[:_MAX_CONTEXT_CHARS].rstrip() + "…"
        return context

    @staticmethod
    def _render_section(label: str, records: Any) -> str:
        if not isinstance(records, list):
            return ""
        lines = [f"{label}："]
        for index, record in enumerate(records, start=1):
            if not isinstance(record, dict):
                continue
            title = _compact(record.get("title") or record.get("标题"), 80)
            if not title:
                continue
            source = _compact(record.get("source") or record.get("来源"), 16)
            published = _short_time(record.get("published_at") or record.get("时间"))
            meta = " ".join(part for part in (published, source) if part)
            suffix = f"（{meta}）" if meta else ""
            lines.append(f"{index}. {title}{suffix}")
            summary = _compact(record.get("summary") or record.get("摘要"))
            if summary:
                lines.append(f"   {summary}")
        return "\n".join(lines) if len(lines) > 1 else ""
