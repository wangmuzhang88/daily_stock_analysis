# -*- coding: utf-8 -*-
"""
===================================
通达信（TDX）远程 MCP 资讯客户端
===================================

只负责「传输 + 解析」，不参与行情主链路，也不注册进 ``DataFetcherManager``。

协议要点：
- 端点为一个 MCP Streamable HTTP 服务，``initialize`` 成功后由响应头
  ``mcp-session-id`` 下发会话标识，后续 ``tools/call`` 必须回传该标识。
- 响应体可能是纯 JSON，也可能是 ``text/event-stream``（``data: {...}`` 行）。

约定：
- 任何失败（缺 Key / 网络 / 协议 / 业务报错）统一抛 ``TdxMcpError``，
  由调用方决定降级，默认不阻断分析主流程。
- 资讯类工具的返回体形如 ``{"ok": true, "data": [[表头...], [行...]]}``，
  这里统一转成 ``List[Dict[str, Any]]``，并把表头映射为稳定的英文字段名。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "https://txmcp.tdx.com.cn:3001/traemcp"
DEFAULT_TIMEOUT_SECONDS = 20.0
PROTOCOL_VERSION = "2024-11-05"

_MAX_SUMMARY_CHARS = 240
_DEFAULT_MAX_ITEMS = 5

# 资讯类工具的表头 -> 稳定字段名。未命中的表头保留原文作为 key。
_HEADER_ALIASES = {
    "标题": "title",
    "时间": "published_at",
    "链接": "url",
    "来源": "source",
    "摘要": "summary",
    "内容": "summary",
    "正文": "summary",
}

# 这些状态码通常意味着会话已失效，重建一次会话后重试。
_SESSION_INVALID_STATUS = frozenset({400, 404, 410})

# 服务端偶发直接断连，做一次有界重试即可，不做长退避。
_MAX_CALL_ATTEMPTS = 2
_RETRY_BACKOFF_SECONDS = 0.8


class TdxMcpError(RuntimeError):
    """通达信 MCP 调用失败（鉴权、网络、协议或业务返回错误）。"""


def _decode_payload(body: Any) -> Dict[str, Any]:
    """把响应体解成 JSON 对象，兼容纯 JSON 与 SSE 两种形态。

    ``text/event-stream`` 响应不带 charset，``requests`` 会按 latin-1 解码，
    因此这里统一接收原始字节并按 UTF-8 解码，避免中文内容被破坏。
    """
    if isinstance(body, (bytes, bytearray)):
        text = bytes(body).decode("utf-8", errors="replace")
    else:
        text = str(body or "")
    text = text.strip()
    if not text:
        raise TdxMcpError("响应体为空")

    if text.startswith("{"):
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise TdxMcpError(f"响应体不是合法 JSON: {exc}") from exc

    # SSE：可能有多条 data: 行，取最后一个可解析的 JSON-RPC 消息。
    last_error: Optional[Exception] = None
    for line in reversed(text.splitlines()):
        if not line.startswith("data:"):
            continue
        chunk = line[len("data:"):].strip()
        if not chunk:
            continue
        try:
            return json.loads(chunk)
        except json.JSONDecodeError as exc:
            last_error = exc
            continue

    detail = f"（解析错误: {last_error}）" if last_error else ""
    raise TdxMcpError(f"响应体中未找到 JSON 负载{detail}: {text[:200]!r}")


def _truncate(value: Any, limit: int = _MAX_SUMMARY_CHARS) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def _table_to_records(rows: Any, *, limit: int) -> List[Dict[str, Any]]:
    """把 ``[[表头...], [行...], ...]`` 转成字典列表。"""
    if not isinstance(rows, list) or len(rows) < 2:
        return []

    headers = rows[0]
    if not isinstance(headers, list) or not headers:
        return []

    records: List[Dict[str, Any]] = []
    for raw in rows[1:]:
        if not isinstance(raw, list) or not raw:
            continue
        record: Dict[str, Any] = {}
        for index, header in enumerate(headers):
            key = str(header).strip()
            value = raw[index] if index < len(raw) else ""
            record[key] = value
            alias = _HEADER_ALIASES.get(key)
            if alias and alias not in record:
                record[alias] = _truncate(value) if alias == "summary" else value
        records.append(record)
        if len(records) >= limit:
            break
    return records


class TdxMcpClient:
    """最小可用的通达信 MCP 客户端，仅覆盖资讯类工具。"""

    def __init__(
        self,
        api_key: Optional[str],
        endpoint: str = DEFAULT_ENDPOINT,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self._endpoint = (endpoint or "").strip() or DEFAULT_ENDPOINT
        self._timeout = float(timeout or DEFAULT_TIMEOUT_SECONDS)
        self._session_id: Optional[str] = None
        self._session_lock = threading.RLock()
        self._request_seq = 0
        self._seq_lock = threading.Lock()

    # ------------------------------------------------------------------ 基础

    @property
    def is_available(self) -> bool:
        """仅在配置了 API Key 时可用。"""
        return bool(self._api_key)

    def close(self) -> None:
        with self._session_lock:
            self._session_id = None

    def _next_request_id(self) -> int:
        with self._seq_lock:
            self._request_seq += 1
            return self._request_seq

    def _headers(self, *, with_session: bool = True) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self._api_key}",
            # 服务端在 keep-alive 复用连接时会直接断开且不回状态行，显式关闭连接更稳。
            "Connection": "close",
        }
        if with_session and self._session_id:
            headers["mcp-session-id"] = self._session_id
        return headers

    def _post(self, payload: Dict[str, Any], *, with_session: bool = True) -> requests.Response:
        try:
            return requests.post(
                self._endpoint,
                headers=self._headers(with_session=with_session),
                json=payload,
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            raise TdxMcpError(f"通达信 MCP 网络请求失败: {exc}") from exc

    # ------------------------------------------------------------------ 会话

    def _initialize(self) -> None:
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_request_id(),
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "daily-stock-analysis", "version": "1.0"},
            },
        }
        response = self._post(payload, with_session=False)

        if response.status_code == 401:
            raise TdxMcpError("通达信 MCP 鉴权失败（API Key 无效或已过期）")
        if response.status_code >= 400:
            raise TdxMcpError(f"通达信 MCP 握手失败: HTTP {response.status_code}")

        session_id = response.headers.get("mcp-session-id")
        if not session_id:
            raise TdxMcpError("通达信 MCP 握手未返回 mcp-session-id")

        body = _decode_payload(response.content)
        if body.get("error"):
            raise TdxMcpError(f"通达信 MCP 握手返回错误: {body.get('error')}")

        self._session_id = session_id

        # MCP 协议要求握手后必须发送 initialized 通知，否则服务端不接收后续请求。
        notice = {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
            "params": {},
        }
        notice_response = self._post(notice)
        if notice_response.status_code >= 400:
            raise TdxMcpError(
                f"通达信 MCP 会话初始化失败: HTTP {notice_response.status_code}"
            )

        logger.info("通达信 MCP 会话已建立: %s", session_id)

    def _ensure_session(self) -> None:
        if self._session_id:
            return
        with self._session_lock:
            if self._session_id:
                return
            self._initialize()

    def _reset_session(self) -> None:
        with self._session_lock:
            self._session_id = None

    # ------------------------------------------------------------------ 调用

    def call_tool(self, tool_name: str, arguments: Optional[Dict[str, Any]] = None) -> str:
        """调用一个 MCP 工具，返回拼接后的文本内容。

        服务端偶发在连续请求时直接断开连接（无状态行），这里做有界重试：
        重新握手后重发一次，仍失败则抛错交给上层降级。
        """
        if not self.is_available:
            raise TdxMcpError("未配置通达信 API Key")

        last_error: Optional[TdxMcpError] = None
        for attempt in range(_MAX_CALL_ATTEMPTS):
            try:
                self._ensure_session()
                response = self._post(self._build_call_payload(tool_name, arguments))
            except TdxMcpError as exc:
                last_error = exc
                self._reset_session()
                if attempt + 1 < _MAX_CALL_ATTEMPTS:
                    time.sleep(_RETRY_BACKOFF_SECONDS * (attempt + 1))
                continue

            if response.status_code in _SESSION_INVALID_STATUS:
                last_error = TdxMcpError(
                    f"通达信 MCP 会话失效: HTTP {response.status_code}"
                )
                self._reset_session()
                continue

            if response.status_code == 401:
                raise TdxMcpError("通达信 MCP 鉴权失败（API Key 无效或已过期）")
            if response.status_code >= 400:
                raise TdxMcpError(
                    f"通达信 MCP 调用 {tool_name} 失败: HTTP {response.status_code}"
                )

            body = _decode_payload(response.content)
            if body.get("error"):
                raise TdxMcpError(
                    f"通达信 MCP 调用 {tool_name} 返回错误: {body.get('error')}"
                )

            result = body.get("result") or {}
            texts = [
                str(item.get("text") or "")
                for item in (result.get("content") or [])
                if isinstance(item, dict) and item.get("type") == "text"
            ]
            content = "\n".join(text for text in texts if text)

            if result.get("isError"):
                raise TdxMcpError(f"通达信 MCP 工具 {tool_name} 执行失败: {content[:200]}")
            return content

        raise last_error or TdxMcpError(f"通达信 MCP 调用 {tool_name} 失败")

    def _build_call_payload(
        self, tool_name: str, arguments: Optional[Dict[str, Any]]
    ) -> Dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": self._next_request_id(),
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments or {}},
        }

    # ------------------------------------------------------------------ 资讯

    def query_table(
        self,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        *,
        limit: int = _DEFAULT_MAX_ITEMS,
    ) -> List[Dict[str, Any]]:
        """调用一个返回 ``{"ok":..., "data":[[表头],[行]]}`` 的资讯类工具。"""
        content = self.call_tool(tool_name, arguments)
        if not content.strip():
            return []
        try:
            payload = json.loads(content)
        except json.JSONDecodeError:
            logger.warning("通达信 MCP 工具 %s 返回非 JSON 内容，已跳过", tool_name)
            return []

        if not isinstance(payload, dict):
            return []
        if payload.get("ok") is False:
            logger.info(
                "通达信 MCP 工具 %s 未命中数据: %s",
                tool_name,
                payload.get("message") or payload.get("error"),
            )
            return []
        return _table_to_records(payload.get("data"), limit=limit)

    def query_news(
        self,
        *,
        name: str,
        symbol: Optional[str] = None,
        begin_date: Optional[str] = None,
        end_date: Optional[str] = None,
        keywords: Optional[str] = None,
        limit: int = _DEFAULT_MAX_ITEMS,
    ) -> List[Dict[str, Any]]:
        return self.query_table(
            "wenda_news_query",
            self._build_arguments(name, symbol, begin_date, end_date, keywords),
            limit=limit,
        )

    def query_reports(
        self,
        *,
        name: str,
        symbol: Optional[str] = None,
        begin_date: Optional[str] = None,
        end_date: Optional[str] = None,
        keywords: Optional[str] = None,
        limit: int = _DEFAULT_MAX_ITEMS,
    ) -> List[Dict[str, Any]]:
        return self.query_table(
            "wenda_report_query",
            self._build_arguments(name, symbol, begin_date, end_date, keywords),
            limit=limit,
        )

    def query_notices(
        self,
        *,
        name: str,
        symbol: Optional[str] = None,
        begin_date: Optional[str] = None,
        end_date: Optional[str] = None,
        keywords: Optional[str] = None,
        limit: int = _DEFAULT_MAX_ITEMS,
    ) -> List[Dict[str, Any]]:
        return self.query_table(
            "wenda_notice_query",
            self._build_arguments(name, symbol, begin_date, end_date, keywords),
            limit=limit,
        )

    def query_macro(self, query: str) -> str:
        """宏观指标查询。``query`` 必须是 ``主体|开始日期|结束日期|关键词|说明``。"""
        return self.call_tool("wenda_macro_query", {"query": query})

    # ------------------------------------------------------------------ 工具

    @staticmethod
    def _build_arguments(
        name: str,
        symbol: Optional[str],
        begin_date: Optional[str],
        end_date: Optional[str],
        keywords: Optional[str],
    ) -> Dict[str, Any]:
        arguments: Dict[str, Any] = {"name": name}
        if symbol:
            arguments["symbol"] = symbol
        if begin_date:
            arguments["bdate"] = begin_date
        if end_date:
            arguments["edate"] = end_date
        if keywords:
            arguments["keywords"] = keywords
        return arguments


def default_date_window(days: int = 7, *, today: Optional[datetime] = None) -> tuple:
    """返回 ``(bdate, edate)``，格式 ``YYYYMMDD``，供资讯类工具使用。"""
    end = today or datetime.now()
    begin = end - timedelta(days=max(int(days), 1))
    return begin.strftime("%Y%m%d"), end.strftime("%Y%m%d")
