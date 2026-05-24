"""Represents a single active Kalshi 15-minute crypto market.

Responsibilities:
- Maintain live orderbook (via WS delta updates)
- Track active ticker and market info
- Run the signal engine every evaluation cycle
- Route orders through the OrderManager (paper or live)
- Emit log events for the UI
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Callable, Optional

from src.api.client import KalshiClient
from src.data.orderbook import LiveOrderBook
from src.models import (
    KalshiMarketInfo,
    MarketConfig,
    MarketState,
    OrderSide,
    OrderType,
    TradeType,
    TradingMode,
)
from src.strategy.signals import SignalEngine
from src.trading.order_manager import OrderManager
from src.trading.paper_trader import PaperTrader

log = logging.getLogger(__name__)


class Market:
    def __init__(
        self,
        config: MarketConfig,
        on_state_change: Optional[Callable[["Market"], None]] = None,
    ) -> None:
        self.config = config
        self._on_state_change = on_state_change
        self._orderbook = LiveOrderBook(config.ticker_series)
        self._paper = PaperTrader(config.ticker_series)
        self._orders = OrderManager(config.ticker_series, self._paper)
        self._signal_engine = SignalEngine(config)
        self._state = MarketState(config=config)
        self._live_client: Optional[KalshiClient] = None

    @property
    def state(self) -> MarketState:
        return self._state

    def set_live_client(self, client: KalshiClient) -> None:
        self._live_client = client
        self._orders.set_live_client(client)

    def on_spot_price(self, price: float) -> None:
        self._signal_engine.on_spot_price(price)

    def on_ws_message(self, msg: dict) -> None:
        msg_type = msg.get("type")
        if msg_type == "orderbook_snapshot":
            self._orderbook.apply_snapshot(msg.get("msg", {}))
        elif msg_type == "orderbook_delta":
            self._orderbook.apply_delta(msg.get("msg", {}))
        elif msg_type == "ticker":
            self._apply_ticker(msg.get("msg", {}))
        self._state.orderbook = self._orderbook.snapshot()
        self._notify()

    def _apply_ticker(self, data: dict) -> None:
        if self._state.market_info:
            info = self._state.market_info
            if data.get("yes_bid") is not None:
                info.yes_bid = data["yes_bid"]
            if data.get("yes_ask") is not None:
                info.yes_ask = data["yes_ask"]
            if data.get("last_price") is not None:
                info.last_price = data["last_price"]
            if data.get("volume") is not None:
                info.volume = data["volume"]

    def set_market_info(self, info: KalshiMarketInfo) -> None:
        prev_ticker = self._state.active_ticker
        self._state.active_ticker = info.ticker
        self._state.market_info = info
        if prev_ticker != info.ticker:
            self._orderbook = LiveOrderBook(info.ticker)
            log.info("%s: active ticker → %s", self.config.name, info.ticker)
        self._notify()

    async def evaluate(self, trade_type_override: Optional[TradeType] = None) -> None:
        """Called periodically to check signals and manage positions."""
        cfg = self.config
        state = self._state

        if not cfg.enabled or state.active_ticker is None:
            return

        trade_type = trade_type_override or cfg.trade_type

        # Sync paper position into state
        if trade_type == TradeType.PAPER:
            state.position = self._paper.position
            state.session_pnl = self._paper.realized_pnl + self._paper.unrealized_pnl(
                state.orderbook.mid if state.orderbook else None
            )

        # Check exit conditions first
        should_exit, exit_reason = self._signal_engine.should_exit(state)
        if should_exit and state.position is not None:
            log.info("%s: exit triggered (%s)", cfg.name, exit_reason)
            await self._orders.close_position(trade_type, state.position, state.orderbook)
            if trade_type == TradeType.PAPER:
                state.position = self._paper.position
                state.session_pnl = self._paper.realized_pnl
                state.session_trades = self._paper.trade_count
            self._notify()
            return

        # Only open new positions in AUTO mode if we have no current position
        if cfg.trading_mode != TradingMode.AUTO or state.position is not None:
            return

        signal = self._signal_engine.evaluate(state)
        state.last_signal = signal
        self._notify()

        if signal.action is None:
            return

        ob = state.orderbook
        if ob is None:
            return

        balance_alloc = None  # sizing handled by max_contracts for paper
        qty = min(cfg.max_contracts, 10)  # default 10 contracts; real sizing uses balance

        log.info(
            "%s: signal %s (gap %.1f¢, conf %.0f%%) → placing order",
            cfg.name,
            signal.action.value,
            signal.fmv_gap or 0,
            (signal.confidence or 0) * 100,
        )

        limit_price = None
        if signal.action == OrderSide.YES and ob.best_ask:
            limit_price = ob.best_ask  # try to buy at best ask
        elif signal.action == OrderSide.NO and ob.best_bid:
            limit_price = 100 - ob.best_bid  # NO ask = 100 - YES bid

        await self._orders.place_order(
            trade_type=trade_type,
            side=signal.action,
            order_type=OrderType.LIMIT,
            quantity=qty,
            limit_price=limit_price,
            orderbook=ob,
        )

        if trade_type == TradeType.PAPER:
            state.position = self._paper.position
        self._notify()

    async def manual_buy(
        self,
        side: OrderSide,
        quantity: int,
        order_type: OrderType,
        limit_price: Optional[int],
        trade_type_override: Optional[TradeType] = None,
    ) -> None:
        trade_type = trade_type_override or self.config.trade_type
        ob = self._state.orderbook
        await self._orders.place_order(trade_type, side, order_type, quantity, limit_price, ob)
        if trade_type == TradeType.PAPER:
            self._state.position = self._paper.position
        self._notify()

    async def close_all(self, trade_type_override: Optional[TradeType] = None) -> None:
        trade_type = trade_type_override or self.config.trade_type
        ob = self._state.orderbook
        await self._orders.close_position(trade_type, self._state.position, ob)
        if trade_type == TradeType.PAPER:
            self._state.position = self._paper.position
            self._state.session_pnl = self._paper.realized_pnl
        self._notify()

    def set_trade_type(self, tt: TradeType) -> None:
        self.config.trade_type = tt
        self._notify()

    def set_trading_mode(self, mode: TradingMode) -> None:
        self.config.trading_mode = mode
        self._notify()

    def _notify(self) -> None:
        if self._on_state_change:
            self._on_state_change(self)
