"""Paper trading simulator: fills against the live orderbook."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from src.models import (
    Order,
    OrderBookSnapshot,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
)


class PaperTrader:
    """Simulates order fills and tracks a paper position for one market."""

    def __init__(self, ticker: str) -> None:
        self.ticker = ticker
        self.position: Optional[Position] = None
        self.orders: list[Order] = []
        self.realized_pnl: float = 0.0
        self.trade_count: int = 0

    def place_order(
        self,
        side: OrderSide,
        order_type: OrderType,
        quantity: int,
        limit_price: Optional[int],
        orderbook: Optional[OrderBookSnapshot],
    ) -> Order:
        order = Order(
            id=str(uuid.uuid4())[:8],
            ticker=self.ticker,
            side=side,
            order_type=order_type,
            quantity=quantity,
            limit_price=limit_price,
            paper=True,
        )
        fill_price = self._simulate_fill(order, orderbook)
        if fill_price is not None:
            order.filled_quantity = quantity
            order.avg_fill_price = fill_price
            order.status = OrderStatus.FILLED
            self._apply_fill(order, fill_price)
        else:
            order.status = OrderStatus.OPEN
        self.orders.append(order)
        return order

    def _simulate_fill(
        self, order: Order, ob: Optional[OrderBookSnapshot]
    ) -> Optional[float]:
        if order.order_type == OrderType.MARKET:
            if ob is None:
                return None
            if order.side == OrderSide.YES:
                return float(ob.best_ask) if ob.best_ask is not None else None
            else:
                # buying NO = selling YES side; use YES bid as NO ask proxy
                return float(100 - ob.best_bid) if ob.best_bid is not None else None
        else:
            # Limit order: fill only if limit_price crosses the market
            lp = order.limit_price
            if lp is None or ob is None:
                return None
            if order.side == OrderSide.YES:
                ask = ob.best_ask
                if ask is not None and lp >= ask:
                    return float(ask)
            else:
                bid = ob.best_bid
                no_ask = 100 - bid if bid is not None else None
                if no_ask is not None and lp >= no_ask:
                    return float(no_ask)
            return None

    def _apply_fill(self, order: Order, fill_price: float) -> None:
        qty = order.quantity
        pos = self.position

        if pos is None:
            self.position = Position(
                ticker=self.ticker,
                side=order.side,
                quantity=qty,
                avg_price=fill_price,
                paper=True,
            )
        elif pos.side == order.side:
            # average in
            total_cost = pos.quantity * pos.avg_price + qty * fill_price
            pos.quantity += qty
            pos.avg_price = total_cost / pos.quantity
        else:
            # closing / reversing
            if qty >= pos.quantity:
                # fully close (and possibly reverse)
                if pos.side == OrderSide.YES:
                    pnl = (fill_price - pos.avg_price) * pos.quantity
                else:
                    pnl = ((100 - fill_price) - pos.avg_price) * pos.quantity
                self.realized_pnl += pnl / 100.0
                self.trade_count += 1
                remaining = qty - pos.quantity
                if remaining > 0:
                    self.position = Position(
                        ticker=self.ticker,
                        side=order.side,
                        quantity=remaining,
                        avg_price=fill_price,
                        paper=True,
                    )
                else:
                    self.position = None
            else:
                # partial close
                if pos.side == OrderSide.YES:
                    pnl = (fill_price - pos.avg_price) * qty
                else:
                    pnl = ((100 - fill_price) - pos.avg_price) * qty
                self.realized_pnl += pnl / 100.0
                pos.quantity -= qty

    def close_position(
        self, orderbook: Optional[OrderBookSnapshot]
    ) -> Optional[Order]:
        if self.position is None:
            return None
        pos = self.position
        close_side = OrderSide.NO if pos.side == OrderSide.YES else OrderSide.YES
        return self.place_order(
            side=close_side,
            order_type=OrderType.MARKET,
            quantity=pos.quantity,
            limit_price=None,
            orderbook=orderbook,
        )

    def unrealized_pnl(self, current_mid: Optional[float]) -> float:
        if self.position is None or current_mid is None:
            return 0.0
        return self.position.unrealized_pnl(current_mid) / 100.0
