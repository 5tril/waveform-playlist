"""Maintains a live order book from Kalshi WebSocket delta updates."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from src.models import OrderBookLevel, OrderBookSnapshot


class LiveOrderBook:
    def __init__(self, ticker: str) -> None:
        self.ticker = ticker
        # price -> quantity mappings
        self._yes_bids: dict[int, int] = {}
        self._yes_asks: dict[int, int] = {}
        self.sequence: int = 0
        self.updated_at: datetime = datetime.utcnow()

    def apply_snapshot(self, data: dict) -> None:
        self._yes_bids.clear()
        self._yes_asks.clear()
        for level in data.get("yes", []):
            price, qty = level[0], level[1]
            if qty > 0:
                self._yes_bids[price] = qty
        for level in data.get("no", []):
            # Kalshi NO side: a NO bid at price p means YES ask at 100-p
            price, qty = level[0], level[1]
            yes_price = 100 - price
            if qty > 0:
                self._yes_asks[yes_price] = qty
        self.sequence = data.get("seq", 0)
        self.updated_at = datetime.utcnow()

    def apply_delta(self, data: dict) -> None:
        for change in data.get("yes", []):
            price, delta = change[0], change[1]
            new_qty = self._yes_bids.get(price, 0) + delta
            if new_qty <= 0:
                self._yes_bids.pop(price, None)
            else:
                self._yes_bids[price] = new_qty
        for change in data.get("no", []):
            price, delta = change[0], change[1]
            yes_price = 100 - price
            new_qty = self._yes_asks.get(yes_price, 0) + delta
            if new_qty <= 0:
                self._yes_asks.pop(yes_price, None)
            else:
                self._yes_asks[yes_price] = new_qty
        self.sequence = data.get("seq", self.sequence + 1)
        self.updated_at = datetime.utcnow()

    def snapshot(self, depth: int = 10) -> OrderBookSnapshot:
        bids = sorted(self._yes_bids.items(), reverse=True)[:depth]
        asks = sorted(self._yes_asks.items())[:depth]
        return OrderBookSnapshot(
            ticker=self.ticker,
            yes_bids=[OrderBookLevel(price=p, quantity=q) for p, q in bids],
            yes_asks=[OrderBookLevel(price=p, quantity=q) for p, q in asks],
            sequence=self.sequence,
            timestamp=self.updated_at,
        )
