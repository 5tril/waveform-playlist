"""Kalshi REST API client with RSA-signed authentication."""

from __future__ import annotations

import base64
import hashlib
import time
from pathlib import Path
from typing import Any, Optional

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from src.models import KalshiMarketInfo, Order, OrderSide, OrderType, Position


class KalshiClient:
    def __init__(
        self,
        key_id: str,
        key_file: str,
        base_url: str = "https://trading-api.kalshi.com/trade-api/v2",
    ) -> None:
        self._key_id = key_id
        self._base_url = base_url.rstrip("/")
        key_path = Path(key_file)
        pem_data = key_path.read_bytes()
        self._private_key = load_pem_private_key(pem_data, password=None)
        self._http = httpx.AsyncClient(base_url=self._base_url, timeout=10.0)

    def _sign(self, method: str, path: str, body: str = "") -> dict[str, str]:
        ts_ms = str(int(time.time() * 1000))
        msg = ts_ms + method.upper() + path + body
        sig = self._private_key.sign(
            msg.encode(),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
        return {
            "KALSHI-ACCESS-KEY": self._key_id,
            "KALSHI-ACCESS-TIMESTAMP": ts_ms,
            "KALSHI-ACCESS-SIGNATURE": base64.b64encode(sig).decode(),
            "Content-Type": "application/json",
        }

    async def _get(self, path: str, params: Optional[dict] = None) -> Any:
        headers = self._sign("GET", path)
        r = await self._http.get(path, headers=headers, params=params)
        r.raise_for_status()
        return r.json()

    async def _post(self, path: str, body: dict) -> Any:
        import json
        raw = json.dumps(body)
        headers = self._sign("POST", path, raw)
        r = await self._http.post(path, headers=headers, content=raw)
        r.raise_for_status()
        return r.json()

    async def _delete(self, path: str) -> Any:
        headers = self._sign("DELETE", path)
        r = await self._http.delete(path, headers=headers)
        r.raise_for_status()
        return r.json()

    async def get_balance(self) -> float:
        """Returns available balance in dollars."""
        data = await self._get("/portfolio/balance")
        return data.get("balance", 0) / 100.0

    async def get_exchange_token(self) -> str:
        """Fetch a short-lived exchange token for WebSocket auth."""
        data = await self._post("/auth/exchange_token", {})
        return data["token"]

    async def find_active_market(self, series_ticker: str) -> Optional[KalshiMarketInfo]:
        """Find the nearest open 15-minute market for a given series."""
        data = await self._get(
            "/markets",
            params={"series_ticker": series_ticker, "status": "open", "limit": 25},
        )
        markets = data.get("markets", [])
        if not markets:
            return None
        # Pick the market closing soonest (first 15-min window)
        from datetime import datetime, timezone

        def close_time(m: dict):
            t = m.get("close_time") or m.get("expiration_time", "")
            try:
                return datetime.fromisoformat(t.replace("Z", "+00:00"))
            except Exception:
                return datetime.max.replace(tzinfo=timezone.utc)

        markets.sort(key=close_time)
        m = markets[0]
        return KalshiMarketInfo(
            ticker=m["ticker"],
            series_ticker=series_ticker,
            title=m.get("title", ""),
            status=m.get("status", "open"),
            yes_bid=m.get("yes_bid"),
            yes_ask=m.get("yes_ask"),
            last_price=m.get("last_price"),
            volume=m.get("volume", 0),
            open_interest=m.get("open_interest", 0),
            close_time=close_time(m),
            strike=m.get("floor_strike") or m.get("cap_strike"),
        )

    async def get_orderbook(self, ticker: str, depth: int = 10) -> dict:
        data = await self._get(f"/markets/{ticker}/orderbook", params={"depth": depth})
        return data.get("orderbook", {})

    async def place_order(
        self,
        ticker: str,
        side: OrderSide,
        order_type: OrderType,
        count: int,
        limit_price: Optional[int] = None,
    ) -> Order:
        body: dict[str, Any] = {
            "ticker": ticker,
            "action": "buy",
            "side": side.value,
            "type": order_type.value,
            "count": count,
        }
        if order_type == OrderType.LIMIT and limit_price is not None:
            body["yes_price"] = limit_price if side == OrderSide.YES else 100 - limit_price

        data = await self._post("/portfolio/orders", body)
        o = data.get("order", data)
        return Order(
            id=o.get("order_id", o.get("id", "unknown")),
            ticker=ticker,
            side=side,
            order_type=order_type,
            quantity=count,
            limit_price=limit_price,
            filled_quantity=o.get("filled_quantity", 0),
            avg_fill_price=o.get("avg_fill_price"),
            status=o.get("status", "pending"),
            paper=False,
        )

    async def cancel_order(self, order_id: str) -> None:
        await self._delete(f"/portfolio/orders/{order_id}")

    async def get_positions(self) -> list[Position]:
        data = await self._get("/portfolio/positions")
        positions = []
        for p in data.get("market_positions", []):
            if p.get("position", 0) == 0:
                continue
            qty = p["position"]
            side = OrderSide.YES if qty > 0 else OrderSide.NO
            positions.append(
                Position(
                    ticker=p["ticker"],
                    side=side,
                    quantity=abs(qty),
                    avg_price=p.get("market_exposure", 0) / max(abs(qty), 1),
                    realized_pnl=p.get("realized_pnl", 0) / 100.0,
                    paper=False,
                )
            )
        return positions

    async def close(self) -> None:
        await self._http.aclose()
