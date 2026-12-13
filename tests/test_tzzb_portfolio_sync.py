# -*- coding: utf-8 -*-
"""Tests for 投资账本 (TZZB) MCP client parsing and portfolio sync."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import select

from src.config import Config
from src.repositories.portfolio_repo import PortfolioRepository
from src.services.portfolio_service import PortfolioService
from src.services.tzzb_mcp_client import (
    TzzbHolding,
    TzzbMcpAuthError,
    TzzbMcpClient,
    TzzbMcpSettings,
    TzzbPortfolioSnapshot,
    _decode_tool_result,
    _to_float,
)
from src.services.tzzb_portfolio_sync import (
    TZZB_CASH_NOTE_PREFIX,
    TZZB_TRADE_UID_PREFIX,
    TzzbPortfolioSyncService,
)
from src.storage import DatabaseManager, PortfolioCashLedger, PortfolioTrade


def _settings(**overrides) -> TzzbMcpSettings:
    payload = {
        "mcp_url": "https://example.invalid/mcp",
        "as_base": "https://example.invalid",
        "token_path": Path(tempfile.gettempdir()) / "tzzb-test-token.json",
        "max_sync_age_minutes": 1440,
        "use_system_proxy": False,
        "account_id": "",
    }
    payload.update(overrides)
    return TzzbMcpSettings(**payload)


def _snapshot(
    *,
    last_sync_time: datetime | None = None,
    available_funds: float = 46563.42,
    holdings: list | None = None,
) -> TzzbPortfolioSnapshot:
    return TzzbPortfolioSnapshot(
        fund_key="43259308",
        account_name="股票账户",
        last_sync_time=last_sync_time if last_sync_time is not None else datetime.now(),
        available_funds=available_funds,
        total_asset=112268.42,
        total_market_value=65705.0,
        position_ratio=0.5852,
        holdings=holdings
        if holdings is not None
        else [
            TzzbHolding(
                symbol="560780",
                name="半导体设备ETF广发",
                quantity=25000,
                cost_price=0.724,
                last_price=0.865,
                market_value=21625.0,
            ),
            TzzbHolding(
                symbol="600685",
                name="中船防务",
                quantity=1000,
                cost_price=24.096,
                last_price=23.76,
                market_value=23760.0,
            ),
        ],
    )


class _FakeClient:
    def __init__(self, snapshot: TzzbPortfolioSnapshot, settings=None) -> None:
        self.snapshot = snapshot
        self.settings = settings or _settings()

    def fetch_portfolio(self) -> TzzbPortfolioSnapshot:
        return self.snapshot

    def has_cached_token(self) -> bool:
        return True


class _AuthFailingClient(_FakeClient):
    def fetch_portfolio(self) -> TzzbPortfolioSnapshot:
        raise TzzbMcpAuthError("投资账本尚未授权")


class TzzbToolResultParsingTest(unittest.TestCase):
    def test_decode_content_text_json(self):
        result = {
            "content": [
                {
                    "type": "text",
                    "text": '{"availableFunds":"46563.4200","holdings":[]}',
                }
            ]
        }
        self.assertEqual(
            _decode_tool_result(name="queryStockPosition", result=result),
            {"availableFunds": "46563.4200", "holdings": []},
        )

    def test_decode_structured_content(self):
        result = {"structuredContent": {"availableFunds": "1"}}
        self.assertEqual(
            _decode_tool_result(name="queryStockPosition", result=result),
            {"availableFunds": "1"},
        )

    def test_decode_error_block_raises(self):
        result = {"isError": True, "content": [{"type": "text", "text": "账户不存在"}]}
        with self.assertRaisesRegex(Exception, "账户不存在"):
            _decode_tool_result(name="queryStockPosition", result=result)

    def test_to_float_handles_empty_and_invalid(self):
        self.assertEqual(_to_float("", field_name="fee"), 0.0)
        self.assertEqual(_to_float(None, field_name="fee"), 0.0)
        self.assertEqual(_to_float(" 0.7240 ", field_name="costPrice"), 0.724)
        with self.assertRaises(Exception):
            _to_float("abc", field_name="costPrice")


class TzzbTokenRefreshTest(unittest.TestCase):
    """refresh_token 单次使用：并发轮换与缓存写入失败都要可恢复。"""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.token_path = Path(self.temp_dir.name) / "token.json"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _write_token(self, access_token: str) -> None:
        self.token_path.write_text(
            json.dumps(
                {
                    "client_id": "cid",
                    "access_token": access_token,
                    "refresh_token": "rt-1",
                    "resource": "https://example.invalid",
                    "token_endpoint": "https://example.invalid/oauth2/token",
                }
            ),
            encoding="utf-8",
        )

    def _client_with_session(self, session):
        settings = _settings(token_path=self.token_path)
        return TzzbMcpClient(settings, session=session)

    def test_refresh_reuses_token_rotated_by_peer_process(self):
        self._write_token("access-old")

        class _PeerRotatingSession:
            def post(self, url, data=None, timeout=None, **kwargs):
                # 模拟另一个进程在本次请求期间完成轮换。
                self_path.write_text(
                    json.dumps({"access_token": "access-new", "refresh_token": "rt-2"}),
                    encoding="utf-8",
                )
                return _FakeResponse(400, text='{"error":"invalid_grant"}')

        self_path = self.token_path
        client = self._client_with_session(_PeerRotatingSession())
        self.assertTrue(client._refresh_access_token())
        self.assertEqual(client._access_token, "access-new")

    def test_refresh_returns_false_when_nothing_rotated(self):
        self._write_token("access-old")

        class _FailingSession:
            def post(self, url, data=None, timeout=None, **kwargs):
                return _FakeResponse(400, text='{"error":"invalid_grant"}')

        client = self._client_with_session(_FailingSession())
        self.assertFalse(client._refresh_access_token())

    def test_save_token_failure_does_not_raise(self):
        directory = Path(self.temp_dir.name) / "dir"
        directory.mkdir()
        client = self._client_with_session(_FakeResponseSession())
        client._save_token({"access_token": "x"})  # 正常路径
        broken = TzzbMcpClient(_settings(token_path=directory), session=_FakeResponseSession())
        broken._save_token({"access_token": "x"})  # 目录不可写时只告警


class _FakeResponse:
    def __init__(self, status_code: int, text: str = "", payload=None) -> None:
        self.status_code = status_code
        self.text = text
        self._payload = payload or {}

    def json(self):
        return self._payload


class _FakeResponseSession:
    def post(self, url, data=None, timeout=None, **kwargs):
        return _FakeResponse(200, payload={"access_token": "x", "expires_in": 299})


class TzzbStaleReasonTest(unittest.TestCase):
    def test_fresh_snapshot_has_no_reason(self):
        self.assertIsNone(_snapshot().stale_reason(1440))

    def test_missing_sync_time_reports_unsynced(self):
        snapshot = TzzbPortfolioSnapshot(
            fund_key="1",
            account_name="股票账户",
            last_sync_time=None,
            available_funds=0.0,
            total_asset=0.0,
            total_market_value=0.0,
            position_ratio=0.0,
            holdings=[],
        )
        self.assertIn("尚未同步", snapshot.stale_reason(1440) or "")

    def test_old_sync_time_reports_age(self):
        stale = _snapshot(last_sync_time=datetime.now() - timedelta(days=3))
        self.assertIn("已超过", stale.stale_reason(1440) or "")


class TzzbPortfolioSyncTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.db_path = Path(self.temp_dir.name) / "tzzb_sync_test.db"
        self.env_path.write_text(
            "\n".join(
                [
                    "STOCK_LIST=600519",
                    "GEMINI_API_KEY=test",
                    "ADMIN_AUTH_ENABLED=false",
                    f"DATABASE_PATH={self.db_path}",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        os.environ["ENV_FILE"] = str(self.env_path)
        os.environ["DATABASE_PATH"] = str(self.db_path)
        Config.reset_instance()
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()
        self.service = PortfolioService()
        self.repo = PortfolioRepository()

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()

    def _syncer(self, snapshot: TzzbPortfolioSnapshot) -> TzzbPortfolioSyncService:
        return TzzbPortfolioSyncService(
            service=self.service,
            client=_FakeClient(snapshot),
            repo=self.repo,
        )

    def _synced_trades(self, account_id: int) -> list:
        with self.db.get_session() as session:
            return list(
                session.execute(
                    select(PortfolioTrade).where(
                        PortfolioTrade.account_id == account_id,
                        PortfolioTrade.trade_uid.like(f"{TZZB_TRADE_UID_PREFIX}%"),
                    )
                ).scalars()
            )

    def _synced_cash(self, account_id: int) -> list:
        with self.db.get_session() as session:
            return list(
                session.execute(
                    select(PortfolioCashLedger).where(
                        PortfolioCashLedger.account_id == account_id,
                        PortfolioCashLedger.note.like(f"{TZZB_CASH_NOTE_PREFIX}%"),
                    )
                ).scalars()
            )

    def test_sync_creates_account_positions_and_cash(self):
        result = self._syncer(_snapshot()).sync()

        self.assertEqual(result["holding_count"], 2)
        self.assertEqual(result["symbols"], ["560780", "600685"])
        self.assertFalse(result["stale"])
        self.assertEqual(result["warnings"], [])

        snapshot = self.service.get_portfolio_snapshot(
            account_id=result["account_id"],
            include_realtime=False,
        )
        account = snapshot["accounts"][0]
        self.assertEqual(account["account_name"], "投资账本·股票账户")
        self.assertAlmostEqual(snapshot["total_cash"], 46563.42, places=4)
        positions = {item["symbol"]: item for item in account["positions"]}
        self.assertAlmostEqual(positions["560780"]["quantity"], 25000.0)
        self.assertAlmostEqual(positions["560780"]["avg_cost"], 0.724, places=6)
        self.assertAlmostEqual(positions["600685"]["quantity"], 1000.0)

    def test_resync_replaces_instead_of_duplicating(self):
        first = self._syncer(_snapshot()).sync()
        second = self._syncer(_snapshot()).sync()

        self.assertEqual(first["account_id"], second["account_id"])
        self.assertEqual(second["replaced_trade_count"], 2)
        self.assertEqual(second["replaced_cash_count"], 1)
        self.assertEqual(len(self._synced_trades(second["account_id"])), 2)
        self.assertEqual(len(self._synced_cash(second["account_id"])), 1)

        snapshot = self.service.get_portfolio_snapshot(
            account_id=second["account_id"],
            include_realtime=False,
        )
        self.assertAlmostEqual(snapshot["total_cash"], 46563.42, places=4)

    def test_resync_follows_new_holdings(self):
        self._syncer(_snapshot()).sync()
        updated = _snapshot(
            holdings=[
                TzzbHolding(
                    symbol="002922",
                    name="伊戈尔",
                    quantity=500,
                    cost_price=20.395,
                    last_price=20.32,
                    market_value=10160.0,
                )
            ]
        )
        result = self._syncer(updated).sync()

        trades = self._synced_trades(result["account_id"])
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0].symbol, "002922")
        self.assertAlmostEqual(trades[0].quantity, 500.0)

    def test_stale_snapshot_reports_warning_but_still_syncs(self):
        stale = _snapshot(last_sync_time=datetime.now() - timedelta(days=5))
        result = self._syncer(stale).sync()

        self.assertTrue(result["stale"])
        self.assertTrue(result["warnings"])
        self.assertIn("已超过", result["warnings"][0])
        self.assertEqual(len(self._synced_trades(result["account_id"])), 2)

    def test_zero_cost_holding_falls_back_to_last_price(self):
        snapshot = _snapshot(
            holdings=[
                TzzbHolding(
                    symbol="600519",
                    name="贵州茅台",
                    quantity=100,
                    cost_price=0.0,
                    last_price=1500.0,
                    market_value=150000.0,
                )
            ]
        )
        result = self._syncer(snapshot).sync()

        trades = self._synced_trades(result["account_id"])
        self.assertEqual(len(trades), 1)
        self.assertAlmostEqual(trades[0].price, 1500.0)

    def test_holding_without_any_price_is_skipped(self):
        snapshot = _snapshot(
            holdings=[
                TzzbHolding(
                    symbol="600519",
                    name="贵州茅台",
                    quantity=100,
                    cost_price=0.0,
                    last_price=0.0,
                    market_value=0.0,
                )
            ],
            available_funds=0.0,
        )
        result = self._syncer(snapshot).sync()

        self.assertEqual(result["holding_count"], 0)
        self.assertTrue(any("成本价" in item for item in result["warnings"]))
        self.assertEqual(self._synced_trades(result["account_id"]), [])

    def test_auth_failure_propagates(self):
        syncer = TzzbPortfolioSyncService(
            service=self.service,
            client=_AuthFailingClient(_snapshot()),
            repo=self.repo,
        )
        with self.assertRaises(TzzbMcpAuthError):
            syncer.sync()

    def test_account_is_reused_when_server_renames_it(self):
        first = self._syncer(_snapshot()).sync()
        renamed = TzzbPortfolioSnapshot(
            fund_key="43259308",
            account_name="股票账户(新)",
            last_sync_time=datetime.now(),
            available_funds=100.0,
            total_asset=100.0,
            total_market_value=0.0,
            position_ratio=0.0,
            holdings=[],
        )
        second = self._syncer(renamed).sync()
        self.assertEqual(first["account_id"], second["account_id"])


class TzzbStockCodeLoadingTest(unittest.TestCase):
    def test_load_stock_codes_normalizes_and_dedupes(self):
        from src.services import tzzb_portfolio_sync as module

        snapshot = _snapshot(
            holdings=[
                TzzbHolding("560780", "ETF", 1, 1.0, 1.0, 1.0),
                TzzbHolding("560780", "ETF", 1, 1.0, 1.0, 1.0),
                TzzbHolding("600685", "中船防务", 1, 1.0, 1.0, 1.0),
            ]
        )
        with patch.object(module, "TzzbMcpClient", return_value=_FakeClient(snapshot)):
            codes = module.load_tzzb_stock_codes()

        self.assertEqual(codes, ["560780", "600685"])


if __name__ == "__main__":
    unittest.main()
