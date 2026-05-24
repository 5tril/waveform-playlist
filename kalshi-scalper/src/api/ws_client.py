"""WebSocket client for Kalshi real-time market data (orderbook + ticker)
and Binance spot price feeds used for FMV calculation.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable, Coroutine, Optional

import websockets
from websockets.exceptions import ConnectionClosed

log = logging.getLogger(__name__)

MessageHandler = Callable[[dict], Coroutine[Any, Any, None]]


class KalshiWebSocket:
    """Subscribes to orderbook_delta and ticker channels for a set of tickers."""

    WS_URL = "wss://trading-api.kalshi.com/trade-api/ws/v2"

    def __init__(self, token: str, on_message: MessageHandler, url: Optional[str] = None) -> None:
        self._token = token
        self._on_message = on_message
        self._url = url or self.WS_URL
        self._ws: Any = None
        self._subscribed: set[str] = set()
        self._msg_id = 0
        self._running = False

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    async def connect(self) -> None:
        self._running = True
        while self._running:
            try:
                async with websockets.connect(self._url) as ws:
                    self._ws = ws
                    # authenticate
                    await ws.send(json.dumps({
                        "id": self._next_id(),
                        "cmd": "login",
                        "params": {"token": self._token},
                    }))
                    # re-subscribe if reconnecting
                    if self._subscribed:
                        await self._subscribe_batch(list(self._subscribed))
                    async for raw in ws:
                        msg = json.loads(raw)
                        await self._on_message(msg)
            except ConnectionClosed as e:
                log.warning("Kalshi WS disconnected (%s), reconnecting…", e)
                await asyncio.sleep(2)
            except Exception as e:
                log.error("Kalshi WS error: %s", e)
                await asyncio.sleep(5)

    async def subscribe(self, tickers: list[str]) -> None:
        new = [t for t in tickers if t not in self._subscribed]
        if not new:
            return
        self._subscribed.update(new)
        if self._ws:
            await self._subscribe_batch(new)

    async def _subscribe_batch(self, tickers: list[str]) -> None:
        await self._ws.send(json.dumps({
            "id": self._next_id(),
            "cmd": "subscribe",
            "params": {
                "channels": ["orderbook_delta", "ticker"],
                "market_tickers": tickers,
            },
        }))

    async def unsubscribe(self, tickers: list[str]) -> None:
        if not self._ws:
            return
        for t in tickers:
            self._subscribed.discard(t)
        await self._ws.send(json.dumps({
            "id": self._next_id(),
            "cmd": "unsubscribe",
            "params": {"market_tickers": tickers},
        }))

    async def stop(self) -> None:
        self._running = False
        if self._ws:
            await self._ws.close()


class BinanceWebSocket:
    """Subscribes to Binance mini-ticker stream for spot price feeds."""

    WS_BASE = "wss://stream.binance.com:9443/stream"

    def __init__(self, symbols: list[str], on_price: Callable[[str, float], Coroutine]) -> None:
        self._symbols = [s.lower() for s in symbols]
        self._on_price = on_price
        self._running = False

    async def connect(self) -> None:
        streams = "/".join(f"{s}@miniTicker" for s in self._symbols)
        url = f"{self.WS_BASE}?streams={streams}"
        self._running = True
        while self._running:
            try:
                async with websockets.connect(url) as ws:
                    async for raw in ws:
                        outer = json.loads(raw)
                        data = outer.get("data", outer)
                        symbol = data.get("s", "")
                        price_str = data.get("c")  # close / last price
                        if symbol and price_str:
                            await self._on_price(symbol.upper(), float(price_str))
            except ConnectionClosed as e:
                log.warning("Binance WS disconnected (%s), reconnecting…", e)
                await asyncio.sleep(2)
            except Exception as e:
                log.error("Binance WS error: %s", e)
                await asyncio.sleep(5)

    async def stop(self) -> None:
        self._running = False
