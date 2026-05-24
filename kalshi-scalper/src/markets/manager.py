"""Orchestrates all 7 markets: WS connections, ticker refresh, eval loop."""

from __future__ import annotations

import asyncio
import logging
from typing import Callable, Optional

from src.api.client import KalshiClient
from src.api.ws_client import BinanceWebSocket, KalshiWebSocket
from src.markets.market import Market
from src.models import MarketConfig, TradeType

log = logging.getLogger(__name__)

EVAL_INTERVAL = 5.0       # seconds between signal evaluations
TICKER_REFRESH = 60.0     # seconds between active-ticker refresh


class MarketManager:
    def __init__(
        self,
        configs: list[MarketConfig],
        kalshi_client: KalshiClient,
        ws_url: str,
        on_update: Optional[Callable[[], None]] = None,
    ) -> None:
        self._client = kalshi_client
        self._ws_url = ws_url
        self._on_update = on_update
        self._global_trade_type: Optional[TradeType] = None

        self.markets: dict[str, Market] = {}
        for cfg in configs:
            m = Market(cfg, on_state_change=self._market_changed)
            m.set_live_client(kalshi_client)
            self.markets[cfg.ticker_series] = m

        # All Binance symbols we need
        self._binance_symbols = [cfg.crypto_feed for cfg in configs if cfg.enabled]

        self._kalshi_ws: Optional[KalshiWebSocket] = None
        self._binance_ws: Optional[BinanceWebSocket] = None

    def _market_changed(self, market: Market) -> None:
        if self._on_update:
            self._on_update()

    def set_global_trade_type(self, tt: Optional[TradeType]) -> None:
        self._global_trade_type = tt
        for m in self.markets.values():
            if tt is not None:
                m.set_trade_type(tt)

    async def _refresh_tickers(self) -> None:
        for series, market in self.markets.items():
            if not market.config.enabled:
                continue
            try:
                info = await self._client.find_active_market(series)
                if info:
                    market.set_market_info(info)
                    if self._kalshi_ws:
                        await self._kalshi_ws.subscribe([info.ticker])
            except Exception as e:
                log.warning("Ticker refresh failed for %s: %s", series, e)
                market.state.error = str(e)

    async def _eval_loop(self) -> None:
        while True:
            await asyncio.sleep(EVAL_INTERVAL)
            for market in self.markets.values():
                try:
                    await market.evaluate(self._global_trade_type)
                except Exception as e:
                    log.error("Eval error %s: %s", market.config.name, e)

    async def _ticker_refresh_loop(self) -> None:
        while True:
            await self._refresh_tickers()
            await asyncio.sleep(TICKER_REFRESH)

    async def _kalshi_ws_handler(self, msg: dict) -> None:
        msg_type = msg.get("type", "")
        ticker = msg.get("msg", {}).get("market_ticker") or msg.get("params", {}).get("market_ticker", "")
        # Route to correct market by ticker
        for market in self.markets.values():
            if market.state.active_ticker == ticker or market.config.ticker_series == ticker:
                market.on_ws_message(msg)
                return

    async def _binance_price_handler(self, symbol: str, price: float) -> None:
        for market in self.markets.values():
            if market.config.crypto_feed.upper() == symbol.upper():
                market.on_spot_price(price)

    async def run(self) -> None:
        # Get WS auth token
        token = await self._client.get_exchange_token()

        self._kalshi_ws = KalshiWebSocket(token, self._kalshi_ws_handler, self._ws_url)
        self._binance_ws = BinanceWebSocket(self._binance_symbols, self._binance_price_handler)

        await asyncio.gather(
            self._kalshi_ws.connect(),
            self._binance_ws.connect(),
            self._ticker_refresh_loop(),
            self._eval_loop(),
        )

    async def close_all_positions(self) -> None:
        tt = self._global_trade_type
        tasks = [m.close_all(tt) for m in self.markets.values() if m.state.position]
        if tasks:
            await asyncio.gather(*tasks)
