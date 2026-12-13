# -*- coding: utf-8 -*-
"""Read-only MCP client for 同花顺「投资账本」(TZZB).

Only read-only tools are exposed by the upstream service; this module never
writes back to 投资账本. Authentication uses OAuth 2.1 (authorization code +
PKCE) with dynamic client registration, and the token is cached outside the
repository so no secret is ever committed.

Data freshness is bounded by 投资账本 PC 端的最后同步时间 (``lastSyncTime``)
rather than realtime broker pushes, so callers must surface that timestamp.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import socket
import threading
import time
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlencode, urlparse

import requests

logger = logging.getLogger(__name__)

DEFAULT_MCP_URL = "https://tzzb.10jqka.com.cn/mcp"
DEFAULT_AS_BASE = "https://tzzb.10jqka.com.cn"
DEFAULT_TOKEN_PATH = Path.home() / ".dsa" / "tzzb_mcp_token.json"
PROTOCOL_VERSION = "2025-06-18"
DEFAULT_MAX_SYNC_AGE_MINUTES = 1440
_TOKEN_REFRESH_WINDOW_SECONDS = 30
_CALLBACK_PATH = "/callback"
_LAST_SYNC_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


class TzzbMcpError(RuntimeError):
    """Raised when the 投资账本 MCP cannot be used safely."""


class TzzbMcpAuthError(TzzbMcpError):
    """Raised when no usable token exists and interactive auth is not allowed."""


@dataclass(frozen=True)
class TzzbMcpSettings:
    """Resolved 投资账本 MCP settings."""

    mcp_url: str
    as_base: str
    token_path: Path
    max_sync_age_minutes: int
    use_system_proxy: bool
    account_id: str = ""

    @classmethod
    def from_env(cls) -> "TzzbMcpSettings":
        token_path = (os.getenv("TZZB_MCP_TOKEN_PATH") or "").strip()
        return cls(
            mcp_url=(os.getenv("TZZB_MCP_URL") or DEFAULT_MCP_URL).strip(),
            as_base=(os.getenv("TZZB_MCP_AS_BASE") or DEFAULT_AS_BASE).strip().rstrip("/"),
            token_path=Path(token_path).expanduser() if token_path else DEFAULT_TOKEN_PATH,
            max_sync_age_minutes=_env_int(
                "TZZB_MCP_MAX_SYNC_AGE_MINUTES",
                DEFAULT_MAX_SYNC_AGE_MINUTES,
                minimum=0,
            ),
            use_system_proxy=_env_flag("TZZB_MCP_USE_SYSTEM_PROXY", default=False),
            account_id=(os.getenv("TZZB_MCP_ACCOUNT_ID") or "").strip(),
        )


@dataclass(frozen=True)
class TzzbHolding:
    """One stock holding reported by 投资账本."""

    symbol: str
    name: str
    quantity: float
    cost_price: float
    last_price: float
    market_value: float


@dataclass(frozen=True)
class TzzbPortfolioSnapshot:
    """Read-only snapshot of one 投资账本 stock account."""

    fund_key: str
    account_name: str
    last_sync_time: Optional[datetime]
    available_funds: float
    total_asset: float
    total_market_value: float
    position_ratio: float
    holdings: List[TzzbHolding] = field(default_factory=list)

    def stale_reason(self, max_age_minutes: int) -> Optional[str]:
        """Return a human-readable reason when the snapshot may be outdated."""

        if self.last_sync_time is None:
            return (
                "投资账本尚未同步：请先打开投资账本 PC 端完成同步，"
                "再重新拉取持仓。"
            )
        if max_age_minutes <= 0:
            return None
        age_minutes = (datetime.now() - self.last_sync_time).total_seconds() / 60.0
        if age_minutes <= max_age_minutes:
            return None
        return (
            "投资账本最后同步时间为 "
            f"{self.last_sync_time.strftime(_LAST_SYNC_TIME_FORMAT)}，"
            f"已超过 {max_age_minutes} 分钟；数据未同步，请先打开投资账本 PC 端同步。"
        )


class _CallbackHandler(BaseHTTPRequestHandler):
    """Capture the OAuth authorization code from the loopback redirect."""

    result: Dict[str, str] = {}

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler contract
        parsed = urlparse(self.path)
        if parsed.path != _CALLBACK_PATH:
            self.send_response(404)
            self.end_headers()
            return
        _CallbackHandler.result = {
            key: values[0] for key, values in parse_qs(parsed.query).items()
        }
        body = (
            "<html><body><h3>投资账本授权已完成，可以关闭此页面。</h3></body></html>"
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        return


def _env_flag(name: str, *, default: bool) -> bool:
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        logger.warning("%s 不是有效整数，回退默认值 %s", name, default)
        return default
    return value if value >= minimum else default


def _build_session(*, use_system_proxy: bool) -> requests.Session:
    session = requests.Session()
    session.trust_env = bool(use_system_proxy)
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/127.0 Safari/537.36"
            ),
        }
    )
    return session


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _to_float(raw: Any, *, field_name: str) -> float:
    """Parse the string-typed numeric fields returned by 投资账本."""

    text = "" if raw is None else str(raw).strip()
    if not text:
        return 0.0
    try:
        return float(text)
    except (TypeError, ValueError) as exc:
        raise TzzbMcpError(f"投资账本返回了无效数值 {field_name}={raw!r}") from exc


def _parse_last_sync_time(raw: Any) -> Optional[datetime]:
    text = "" if raw is None else str(raw).strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, _LAST_SYNC_TIME_FORMAT)
    except ValueError:
        logger.warning("投资账本 lastSyncTime 格式无法解析: %r", raw)
        return None


def _parse_mcp_body(response: requests.Response) -> Optional[Dict[str, Any]]:
    content_type = response.headers.get("Content-Type", "")
    text = response.text.strip()
    if "text/event-stream" in content_type:
        payloads = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
        text = payloads[-1] if payloads else ""
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise TzzbMcpError(f"投资账本 MCP 返回了非 JSON 响应: {text[:200]}")


class TzzbMcpClient:
    """Minimal MCP client for the read-only 投资账本 tool set."""

    def __init__(
        self,
        settings: Optional[TzzbMcpSettings] = None,
        *,
        session: Optional[requests.Session] = None,
    ) -> None:
        self.settings = settings or TzzbMcpSettings.from_env()
        self._session = session or _build_session(
            use_system_proxy=self.settings.use_system_proxy
        )
        self._session_id: Optional[str] = None
        self._access_token: Optional[str] = None
        self._request_id = 0

    # ------------------------------------------------------------------
    # Auth
    # ------------------------------------------------------------------
    def has_cached_token(self) -> bool:
        cached = self._load_token()
        return bool(cached and cached.get("access_token"))

    def authorize(self, *, open_browser: bool = True, timeout_seconds: int = 300) -> Dict[str, Any]:
        """Run the full DCR + PKCE authorization flow and cache the token."""

        as_meta = self._fetch_as_metadata()
        port = _free_port()
        redirect_uri = f"http://127.0.0.1:{port}{_CALLBACK_PATH}"
        client = self._register_client(
            registration_endpoint=as_meta["registration_endpoint"],
            redirect_uri=redirect_uri,
        )
        token_response = self._run_authorization_code_flow(
            as_meta=as_meta,
            client=client,
            redirect_uri=redirect_uri,
            timeout_seconds=timeout_seconds,
            open_browser=open_browser,
        )
        access_token = str(token_response.get("access_token") or "")
        if not access_token:
            raise TzzbMcpAuthError(f"投资账本 token 响应异常: {token_response}")
        token_data = {
            "client_id": client["client_id"],
            "client_secret": client.get("client_secret"),
            "token_endpoint_auth_method": client["_token_endpoint_auth_method"],
            "redirect_uri": redirect_uri,
            "resource": self._resource,
            "mcp_url": self.settings.mcp_url,
            "token_endpoint": as_meta["token_endpoint"],
            "access_token": access_token,
            "refresh_token": token_response.get("refresh_token"),
            "expires_at": time.time() + float(token_response.get("expires_in") or 3600),
        }
        self._save_token(token_data)
        self._access_token = access_token
        return token_data

    @property
    def _resource(self) -> str:
        return self.settings.as_base

    def _load_token(self) -> Optional[Dict[str, Any]]:
        try:
            return json.loads(self.settings.token_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def _save_token(self, data: Dict[str, Any]) -> None:
        path = self.settings.token_path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            # 缓存写不进去只影响下次能否复用授权，不应中断本次同步。
            logger.warning("投资账本 token 缓存写入失败（%s）: %s", path, exc)
            return
        try:
            path.chmod(0o600)
        except OSError:  # pragma: no cover - Windows 无 POSIX 权限位
            pass

    def _fetch_as_metadata(self) -> Dict[str, Any]:
        response = self._session.get(
            f"{self.settings.as_base}/.well-known/oauth-authorization-server",
            timeout=20,
        )
        if response.status_code != 200:
            raise TzzbMcpError(
                f"读取投资账本授权服务器元数据失败: HTTP {response.status_code}"
            )
        return response.json()

    def _register_client(
        self,
        *,
        registration_endpoint: str,
        redirect_uri: str,
    ) -> Dict[str, Any]:
        base_payload = {
            "client_name": "daily_stock_analysis",
            "redirect_uris": [redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "application_type": "native",
        }
        last_error = ""
        for auth_method in ("none", "client_secret_post"):
            payload = dict(base_payload, token_endpoint_auth_method=auth_method)
            response = self._session.post(registration_endpoint, json=payload, timeout=20)
            if response.status_code in (200, 201):
                data = response.json()
                data["_token_endpoint_auth_method"] = auth_method
                return data
            last_error = f"HTTP {response.status_code}: {response.text[:300]}"
        raise TzzbMcpAuthError(f"投资账本动态客户端注册失败: {last_error}")

    def _run_authorization_code_flow(
        self,
        *,
        as_meta: Dict[str, Any],
        client: Dict[str, Any],
        redirect_uri: str,
        timeout_seconds: int,
        open_browser: bool,
    ) -> Dict[str, Any]:
        verifier = _b64url(secrets.token_bytes(64))
        challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
        state = _b64url(secrets.token_bytes(16))
        params = {
            "response_type": "code",
            "client_id": client["client_id"],
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": self._resource,
        }
        authorize_url = f"{as_meta['authorization_endpoint']}?{urlencode(params)}"

        parsed = urlparse(redirect_uri)
        _CallbackHandler.result = {}
        server = HTTPServer(
            (parsed.hostname or "127.0.0.1", parsed.port or 80), _CallbackHandler
        )
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()

        logger.info("请完成投资账本授权（%s 秒内）: %s", timeout_seconds, authorize_url)
        if open_browser:
            try:
                webbrowser.open(authorize_url)
            except Exception:  # pragma: no cover - 打开浏览器失败时保留手写 URL
                logger.warning("自动打开浏览器失败，请手动访问授权链接")

        deadline = time.time() + timeout_seconds
        try:
            while time.time() < deadline and not _CallbackHandler.result:
                time.sleep(0.3)
        finally:
            server.server_close()

        result = _CallbackHandler.result
        if not result:
            raise TzzbMcpAuthError(
                f"投资账本授权超时，请重新授权或手动访问: {authorize_url}"
            )
        if result.get("state") != state:
            raise TzzbMcpAuthError("投资账本授权失败: state 不匹配")
        if result.get("error"):
            raise TzzbMcpAuthError(
                "投资账本授权失败: "
                f"{result.get('error')} {result.get('error_description', '')}".strip()
            )
        code = result.get("code")
        if not code:
            raise TzzbMcpAuthError(f"投资账本授权回调缺少 code: {result}")

        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client["client_id"],
            "code_verifier": verifier,
            "resource": self._resource,
        }
        if client.get("client_secret"):
            form["client_secret"] = client["client_secret"]
        response = self._session.post(as_meta["token_endpoint"], data=form, timeout=30)
        if response.status_code != 200:
            raise TzzbMcpAuthError(
                f"投资账本换取 token 失败: HTTP {response.status_code} {response.text[:200]}"
            )
        return response.json()

    def _refresh_access_token(self) -> bool:
        cached = self._load_token()
        if not cached or not cached.get("refresh_token"):
            return False
        token_endpoint = cached.get("token_endpoint") or (
            f"{self.settings.as_base}/oauth2/token"
        )
        form = {
            "grant_type": "refresh_token",
            "refresh_token": cached["refresh_token"],
            "client_id": cached.get("client_id", ""),
            "resource": cached.get("resource") or self._resource,
        }
        if cached.get("client_secret"):
            form["client_secret"] = cached["client_secret"]
        try:
            response = self._session.post(token_endpoint, data=form, timeout=30)
        except requests.RequestException as exc:
            logger.warning("投资账本刷新 token 请求失败: %s", exc)
            return False
        if response.status_code != 200:
            # refresh_token 是单次使用的：服务进程与 CLI 可能同时读到同一个 RT，
            # 先成功的一方轮换后会写回新的 access_token。此时直接复用对端结果，
            # 而不是把「并发轮换」误判为授权失效。
            peer = self._load_token()
            peer_token = str((peer or {}).get("access_token") or "")
            if peer_token and peer_token != str(cached.get("access_token") or ""):
                logger.info("检测到其它进程已完成 token 轮换，复用新的 access_token")
                self._access_token = peer_token
                self._session_id = None
                return True
            logger.warning(
                "投资账本刷新 token 失败: HTTP %s %s",
                response.status_code,
                response.text[:200],
            )
            return False
        payload = response.json()
        access_token = str(payload.get("access_token") or "")
        if not access_token:
            return False
        cached.update(
            {
                "access_token": access_token,
                "refresh_token": payload.get("refresh_token") or cached.get("refresh_token"),
                "expires_at": time.time() + float(payload.get("expires_in") or 3600),
            }
        )
        self._save_token(cached)
        self._access_token = access_token
        # 换新 token 后旧 MCP 会话不再复用，避免带着旧 session 触发二次 401。
        self._session_id = None
        return True

    def _ensure_access_token(self, *, allow_interactive: bool) -> str:
        if self._access_token:
            return self._access_token
        cached = self._load_token()
        if cached and cached.get("access_token"):
            # access_token 有效期很短（上游 expires_in 约为 300 秒），临近过期时
            # 先尝试 refresh，避免每次都靠一次 401 才发现失效。
            expires_at = float(cached.get("expires_at") or 0)
            if expires_at and expires_at <= time.time() + _TOKEN_REFRESH_WINDOW_SECONDS:
                if self._refresh_access_token():
                    return str(self._access_token)
            self._access_token = str(cached["access_token"])
            return self._access_token
        if self._refresh_access_token():
            return str(self._access_token)
        if not allow_interactive:
            raise TzzbMcpAuthError(
                "投资账本授权已失效（上游 refresh_token 单次使用且有效期很短）；"
                "请在本机运行 `python main.py --portfolio tzzb` 重新授权。"
            )
        self.authorize(open_browser=True)
        token = self._load_token() or {}
        access_token = str(token.get("access_token") or "")
        if not access_token:
            raise TzzbMcpAuthError("投资账本授权完成但未拿到 access_token")
        self._access_token = access_token
        return access_token

    # ------------------------------------------------------------------
    # JSON-RPC over Streamable HTTP
    # ------------------------------------------------------------------
    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    def _post(
        self,
        payload: Dict[str, Any],
        *,
        access_token: str,
        expect_body: bool = True,
    ) -> Optional[Dict[str, Any]]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {access_token}",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        try:
            response = self._session.post(
                self.settings.mcp_url, json=payload, headers=headers, timeout=120
            )
        except requests.RequestException as exc:
            raise TzzbMcpError(f"投资账本 MCP 请求失败: {exc}") from exc
        session_id = response.headers.get("Mcp-Session-Id")
        if session_id:
            self._session_id = session_id
        if response.status_code == 401:
            raise TzzbMcpAuthError("投资账本 MCP 鉴权失败（401），请重新授权")
        if response.status_code >= 400:
            raise TzzbMcpError(
                f"投资账本 MCP 请求失败: HTTP {response.status_code} {response.text[:200]}"
            )
        if not expect_body:
            return None
        body = _parse_mcp_body(response)
        if body is None:
            raise TzzbMcpError("投资账本 MCP 返回了空响应")
        if body.get("error"):
            error = body["error"]
            message = error.get("message") if isinstance(error, dict) else error
            raise TzzbMcpError(f"投资账本 MCP 调用失败: {message}")
        return body

    def _initialize(self, *, access_token: str) -> None:
        self._session_id = None
        self._post(
            {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "daily_stock_analysis", "version": "1.0"},
                },
            },
            access_token=access_token,
        )
        self._post(
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            access_token=access_token,
            expect_body=False,
        )

    def _request(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        access_token = self._ensure_access_token(allow_interactive=False)
        for attempt in (0, 1):
            if self._session_id is None:
                self._initialize(access_token=access_token)
            try:
                body = self._post(
                    {
                        "jsonrpc": "2.0",
                        "id": self._next_id(),
                        "method": method,
                        "params": params,
                    },
                    access_token=access_token,
                )
            except TzzbMcpAuthError:
                if attempt == 0 and self._refresh_access_token():
                    access_token = str(self._access_token)
                    continue
                raise
            if body is None or "result" not in body:
                raise TzzbMcpError(f"投资账本 MCP 响应缺少 result: {body}")
            return body["result"]
        raise TzzbMcpError(f"投资账本 MCP 调用失败: {method}")

    def list_tools(self) -> List[Dict[str, Any]]:
        result = self._request("tools/list", {})
        return list(result.get("tools") or [])

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Any:
        """Call one tool and return its decoded JSON payload."""

        result = self._request(
            "tools/call", {"name": name, "arguments": arguments or {}}
        )
        return _decode_tool_result(name=name, result=result)

    # ------------------------------------------------------------------
    # 投资账本 domain calls (read-only)
    # ------------------------------------------------------------------
    def fetch_stock_accounts(self) -> List[Dict[str, str]]:
        payload = self.call_tool("promptAccountSelection", {"scope": "stock"})
        accounts = payload.get("fund_key") if isinstance(payload, dict) else None
        if not isinstance(accounts, list):
            return []
        normalized: List[Dict[str, str]] = []
        for item in accounts:
            if not isinstance(item, dict):
                continue
            fund_key = str(item.get("id") or "").strip()
            if not fund_key:
                continue
            normalized.append(
                {
                    "fund_key": fund_key,
                    "name": str(item.get("name") or "").strip(),
                    "last_sync_time": str(item.get("lastSyncTime") or "").strip(),
                }
            )
        return normalized

    def fetch_portfolio(self) -> TzzbPortfolioSnapshot:
        """Fetch the selected stock account plus its holdings."""

        accounts = self.fetch_stock_accounts()
        if not accounts:
            raise TzzbMcpError(
                "投资账本没有返回可用的股票账户；请先打开投资账本 PC 端完成同步。"
            )
        selected = accounts[0]
        if self.settings.account_id:
            matched = [
                item
                for item in accounts
                if item["fund_key"] == self.settings.account_id
            ]
            if not matched:
                raise TzzbMcpError(
                    "TZZB_MCP_ACCOUNT_ID 未匹配到投资账本股票账户: "
                    f"{self.settings.account_id}"
                )
            selected = matched[0]

        payload = self.call_tool(
            "queryStockPosition",
            {
                "fundKey": selected["fund_key"],
                "rzrqFundKey": "",
                "manualId": "",
            },
        )
        if not isinstance(payload, dict):
            raise TzzbMcpError("投资账本持仓接口返回了非对象结构")

        holdings: List[TzzbHolding] = []
        for item in payload.get("holdings") or []:
            if not isinstance(item, dict):
                continue
            quantity = _to_float(item.get("holdQuantity"), field_name="holdQuantity")
            if quantity <= 0:
                continue
            symbol = str(item.get("stockCode") or "").strip().upper()
            if not symbol:
                raise TzzbMcpError("投资账本持仓缺少 stockCode")
            holdings.append(
                TzzbHolding(
                    symbol=symbol,
                    name=str(item.get("stockName") or "").strip(),
                    quantity=quantity,
                    cost_price=_to_float(item.get("costPrice"), field_name="costPrice"),
                    last_price=_to_float(item.get("currentPrice"), field_name="currentPrice"),
                    market_value=_to_float(item.get("marketValue"), field_name="marketValue"),
                )
            )

        return TzzbPortfolioSnapshot(
            fund_key=selected["fund_key"],
            account_name=selected["name"] or "股票账户",
            last_sync_time=_parse_last_sync_time(selected["last_sync_time"]),
            available_funds=_to_float(payload.get("availableFunds"), field_name="availableFunds"),
            total_asset=_to_float(payload.get("totalAsset"), field_name="totalAsset"),
            total_market_value=_to_float(
                payload.get("totalMarketValue"), field_name="totalMarketValue"
            ),
            position_ratio=_to_float(payload.get("positionRatio"), field_name="positionRatio"),
            holdings=holdings,
        )


def _decode_tool_result(*, name: str, result: Dict[str, Any]) -> Any:
    """Decode the MCP tool result into the JSON payload 投资账本 embeds as text."""

    if result.get("isError"):
        message = _first_text_block(result) or "未知错误"
        raise TzzbMcpError(f"投资账本工具 {name} 返回错误: {message}")

    structured = result.get("structuredContent")
    if isinstance(structured, dict) and structured:
        return structured

    text = _first_text_block(result)
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise TzzbMcpError(
            f"投资账本工具 {name} 返回了非 JSON 文本: {text[:200]}"
        ) from exc


def _first_text_block(result: Dict[str, Any]) -> str:
    for block in result.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            return str(block.get("text") or "").strip()
    return ""


def load_snapshot(*, allow_interactive: bool = False) -> TzzbPortfolioSnapshot:
    """Convenience helper used by CLI entry points."""

    client = TzzbMcpClient()
    if allow_interactive and not client.has_cached_token():
        client.authorize(open_browser=True)
    return client.fetch_portfolio()
