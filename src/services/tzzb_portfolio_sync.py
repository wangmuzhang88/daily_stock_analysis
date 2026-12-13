# -*- coding: utf-8 -*-
"""Sync 同花顺「投资账本」holdings into the local portfolio ledger.

The MCP service is read-only and only exposes the *current* position snapshot,
so the ledger keeps one opening ``buy`` row per holding (uid prefix ``tzzb:``)
plus one cash row for available funds. Re-syncing replaces those rows, which
keeps the replay-based snapshot idempotent: the same 投资账本 snapshot always
produces exactly one position per holding and one cash balance.

Cost basis therefore equals 投资账本 的持仓成本价，已实现盈亏不包含历史交易，
这两点会通过 ``limitations`` 显式暴露给调用方。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Any, Dict, List, Optional

from data_provider.base import canonical_stock_code
from src.repositories.portfolio_repo import PortfolioRepository
from src.services.portfolio_service import PortfolioService
from src.services.stock_code_utils import normalize_code
from src.services.tzzb_mcp_client import (
    TzzbHolding,
    TzzbMcpAuthError,
    TzzbMcpClient,
    TzzbPortfolioSnapshot,
)

logger = logging.getLogger(__name__)

TZZB_BROKER = "tzzb"
TZZB_TRADE_UID_PREFIX = "tzzb:"
TZZB_CASH_NOTE_PREFIX = "tzzb:"
TZZB_ACCOUNT_NAME_PREFIX = "投资账本·"
TZZB_BASE_CURRENCY = "CNY"
TZZB_MARKET = "cn"


@dataclass(frozen=True)
class _MappedHolding:
    symbol: str
    name: str
    quantity: float
    cost_price: float


class TzzbPortfolioSyncService:
    """Idempotent 投资账本 → portfolio ledger sync."""

    def __init__(
        self,
        service: Optional[PortfolioService] = None,
        client: Optional[TzzbMcpClient] = None,
        repo: Optional[PortfolioRepository] = None,
    ) -> None:
        self.service = service or PortfolioService()
        self.repo = repo or self.service.repo
        self.client = client

    def sync(self) -> Dict[str, Any]:
        client = self.client or TzzbMcpClient()
        snapshot = client.fetch_portfolio()
        warnings: List[str] = []
        stale_reason = snapshot.stale_reason(client.settings.max_sync_age_minutes)
        if stale_reason:
            warnings.append(stale_reason)

        account = self._ensure_account(snapshot)
        trade_date = self._trade_date(snapshot)
        holdings, skipped = self._map_holdings(snapshot.holdings)
        if skipped:
            warnings.append(
                "已跳过缺少有效成本价的持仓: " + ", ".join(skipped)
            )

        with self.repo.portfolio_write_session() as session:
            replaced_trade_count = self.repo.delete_trades_by_uid_prefix_in_session(
                session=session,
                account_id=account["id"],
                uid_prefix=TZZB_TRADE_UID_PREFIX,
            )
            replaced_cash_count = self.repo.delete_cash_ledger_by_note_prefix_in_session(
                session=session,
                account_id=account["id"],
                note_prefix=TZZB_CASH_NOTE_PREFIX,
            )
            for holding in holdings:
                self.repo.add_trade_in_session(
                    session=session,
                    account_id=account["id"],
                    trade_uid=f"{TZZB_TRADE_UID_PREFIX}{snapshot.fund_key}:{holding.symbol}",
                    symbol=holding.symbol,
                    market=TZZB_MARKET,
                    currency=TZZB_BASE_CURRENCY,
                    trade_date=trade_date,
                    side="buy",
                    quantity=holding.quantity,
                    price=holding.cost_price,
                    fee=0.0,
                    tax=0.0,
                    note=f"投资账本同步 {snapshot.account_name}",
                    dedup_hash=None,
                )
            if holdings:
                # 期初入金 = 可用资金 + 持仓成本：换仓买入会从现金中扣减成本，
                # 这样 replay 得到的 total_cash 才等于投资账本可用资金。
                opening_cash = snapshot.available_funds + sum(
                    holding.quantity * holding.cost_price for holding in holdings
                )
                self.repo.add_cash_ledger_in_session(
                    session=session,
                    account_id=account["id"],
                    event_date=trade_date,
                    direction="in",
                    amount=opening_cash,
                    currency=TZZB_BASE_CURRENCY,
                    note=f"{TZZB_CASH_NOTE_PREFIX}opening_balance",
                )
            elif snapshot.available_funds > 0:
                self.repo.add_cash_ledger_in_session(
                    session=session,
                    account_id=account["id"],
                    event_date=trade_date,
                    direction="in",
                    amount=snapshot.available_funds,
                    currency=TZZB_BASE_CURRENCY,
                    note=f"{TZZB_CASH_NOTE_PREFIX}available_funds",
                )

        last_sync_text = (
            snapshot.last_sync_time.strftime("%Y-%m-%d %H:%M:%S")
            if snapshot.last_sync_time
            else None
        )
        logger.info(
            "投资账本持仓同步完成: account_id=%s holdings=%s last_sync=%s",
            account["id"],
            len(holdings),
            last_sync_text,
        )
        return {
            "account_id": account["id"],
            "account_name": account["name"],
            "fund_key": snapshot.fund_key,
            "last_sync_time": last_sync_text,
            "stale": bool(stale_reason),
            "warnings": warnings,
            "holding_count": len(holdings),
            "symbols": [holding.symbol for holding in holdings],
            "available_funds": snapshot.available_funds,
            "total_market_value": snapshot.total_market_value,
            "total_asset": snapshot.total_asset,
            "replaced_trade_count": replaced_trade_count,
            "replaced_cash_count": replaced_cash_count,
            "limitations": ["cost_basis_from_ledger_sync", "realized_pnl_not_included"],
        }

    def _ensure_account(self, snapshot: TzzbPortfolioSnapshot) -> Dict[str, Any]:
        expected_name = f"{TZZB_ACCOUNT_NAME_PREFIX}{snapshot.account_name}"[:64]
        accounts = self.service.list_accounts(include_inactive=True)
        broker_accounts = [
            item
            for item in accounts
            if str(item.get("broker") or "").strip().lower() == TZZB_BROKER
        ]
        for item in broker_accounts:
            if item.get("name") == expected_name and item.get("is_active"):
                return item
        if len(broker_accounts) == 1 and broker_accounts[0].get("is_active"):
            # 投资账本账户名变更时复用已有账户，避免产生重复账户。
            return broker_accounts[0]
        for item in broker_accounts:
            if item.get("name") == expected_name:
                updated = self.service.update_account(item["id"], is_active=True)
                if updated is not None:
                    return updated
        return self.service.create_account(
            name=expected_name,
            broker=TZZB_BROKER,
            market=TZZB_MARKET,
            base_currency=TZZB_BASE_CURRENCY,
        )

    @staticmethod
    def _trade_date(snapshot: TzzbPortfolioSnapshot) -> date:
        if snapshot.last_sync_time is None:
            return date.today()
        return snapshot.last_sync_time.date()

    @staticmethod
    def _map_holdings(
        holdings: List[TzzbHolding],
    ) -> "tuple[List[_MappedHolding], List[str]]":
        mapped: List[_MappedHolding] = []
        skipped: List[str] = []
        seen: set = set()
        for item in holdings:
            symbol = canonical_stock_code(item.symbol)
            if not symbol:
                skipped.append(item.symbol or "<空代码>")
                continue
            cost_price = item.cost_price if item.cost_price > 0 else item.last_price
            if cost_price <= 0:
                skipped.append(f"{symbol}({item.name})")
                continue
            if symbol in seen:
                skipped.append(f"{symbol}(重复)")
                continue
            seen.add(symbol)
            mapped.append(
                _MappedHolding(
                    symbol=symbol,
                    name=item.name,
                    quantity=item.quantity,
                    cost_price=cost_price,
                )
            )
        return mapped, skipped


def load_tzzb_stock_codes(*, allow_interactive_auth: bool = True) -> List[str]:
    """Return analysis codes for every non-zero 投资账本 holding."""

    client = TzzbMcpClient()
    try:
        snapshot = client.fetch_portfolio()
    except TzzbMcpAuthError:
        if not allow_interactive_auth:
            # 定时任务没有交互窗口，不能阻塞等待浏览器回调。
            raise
        logger.warning("投资账本授权已失效，开始重新授权...")
        client.authorize(open_browser=True)
        snapshot = client.fetch_portfolio()
    stale_reason = snapshot.stale_reason(client.settings.max_sync_age_minutes)
    if stale_reason:
        logger.warning(stale_reason)

    codes: List[str] = []
    skipped: List[str] = []
    for holding in snapshot.holdings:
        normalized = normalize_code(holding.symbol)
        if not normalized:
            skipped.append(holding.symbol)
            continue
        if normalized not in codes:
            codes.append(normalized)
    if skipped:
        logger.warning(
            "已跳过 %d 个无法识别的投资账本持仓代码: %s",
            len(skipped),
            ", ".join(skipped),
        )
    logger.info(
        "已从投资账本加载 %d 只持仓（账户: %s，最后同步: %s）: %s",
        len(codes),
        snapshot.account_name,
        snapshot.last_sync_time or "未知",
        ", ".join(codes),
    )
    return codes
