"""Routes orders to either the paper trader or the live Kalshi API."""

from __future__ import annotations

import logging
from typing import Optional

from src.api.client import KalshiClient
from src.models import (
    Order,
    OrderBookSnapshot,
    OrderSide,
    OrderType,
    Position,
    TradeType,
)
from src.trading.paper_trader import PaperTrader

log = logging.getLogger(__name__)


class OrderManager:
    def __init__(self, ticker: str, paper_trader: PaperTrader) -> None:
        self.ticker = ticker
        self._paper = paper_trader
        self._live_client: Optional[KalshiClient] = None

    def set_live_client(self, client: KalshiClient) -> None:
        self._live_client = client

    async def place_order(
        self,
        trade_type: TradeType,
        side: OrderSide,
        order_type: OrderType,
        quantity: int,
        limit_price: Optional[int] = None,
        orderbook: Optional[OrderBookSnapshot] = None,
    ) -> Optional[Order]:
        if trade_type == TradeType.PAPER:
            order = self._paper.place_order(side, order_type, quantity, limit_price, orderbook)
            log.info("[PAPER] %s %s %d @ %s", self.ticker, side.value, quantity, limit_price)
            return order

        if self._live_client is None:
            log.error("Live client not set, cannot place live order")
            return None
        try:
            order = await self._live_client.place_order(
                ticker=self.ticker,
                side=side,
                order_type=order_type,
                count=quantity,
                limit_price=limit_price,
            )
            log.info("[LIVE] %s %s %d @ %s → %s", self.ticker, side.value, quantity, limit_price, order.id)
            return order
        except Exception as e:
            log.error("Live order failed: %s", e)
            return None

    async def close_position(
        self,
        trade_type: TradeType,
        position: Optional[Position],
        orderbook: Optional[OrderBookSnapshot] = None,
    ) -> Optional[Order]:
        if position is None:
            return None
        close_side = OrderSide.NO if position.side == OrderSide.YES else OrderSide.YES
        return await self.place_order(
            trade_type=trade_type,
            side=close_side,
            order_type=OrderType.MARKET,
            quantity=position.quantity,
            orderbook=orderbook,
        )
