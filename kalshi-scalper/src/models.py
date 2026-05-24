from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field


class TradingMode(str, Enum):
    AUTO = "auto"
    MANUAL = "manual"


class TradeType(str, Enum):
    PAPER = "paper"
    LIVE = "live"


class OrderSide(str, Enum):
    YES = "yes"   # buy YES contracts (bet it resolves YES)
    NO = "no"     # buy NO contracts (bet it resolves NO)


class OrderType(str, Enum):
    MARKET = "market"
    LIMIT = "limit"


class OrderStatus(str, Enum):
    PENDING = "pending"
    OPEN = "open"
    FILLED = "filled"
    CANCELED = "canceled"
    PARTIALLY_FILLED = "partially_filled"


class MarketConfig(BaseModel):
    ticker_series: str
    name: str
    allocation_pct: float = Field(ge=0.0, le=100.0)
    max_contracts: int = Field(ge=1)
    entry_threshold: int   # cents (0-100): min |fmv_gap| to open
    take_profit: int       # cents: close when mark moves this far in our favour
    stop_loss: int         # cents: close when mark moves this far against us
    roc_max: float         # %/min: skip entry if crypto spot ROC exceeds this
    roc_window_min: int = Field(ge=1)
    fmv_threshold: int     # cents: min |fmv - kalshi_mid| to generate a signal
    vol_window_min: int = Field(ge=1)
    enabled: bool = True
    trade_type: TradeType = TradeType.PAPER
    trading_mode: TradingMode = TradingMode.AUTO
    crypto_feed: str       # Binance symbol e.g. "BTCUSDT"


class OrderBookLevel(BaseModel):
    price: int      # cents (0-100)
    quantity: int


class OrderBookSnapshot(BaseModel):
    ticker: str
    yes_bids: list[OrderBookLevel] = []
    yes_asks: list[OrderBookLevel] = []
    sequence: int = 0
    timestamp: datetime = Field(default_factory=datetime.utcnow)

    @property
    def best_bid(self) -> Optional[int]:
        return self.yes_bids[0].price if self.yes_bids else None

    @property
    def best_ask(self) -> Optional[int]:
        return self.yes_asks[0].price if self.yes_asks else None

    @property
    def mid(self) -> Optional[float]:
        b, a = self.best_bid, self.best_ask
        if b is not None and a is not None:
            return (b + a) / 2
        return None

    @property
    def spread(self) -> Optional[int]:
        b, a = self.best_bid, self.best_ask
        if b is not None and a is not None:
            return a - b
        return None


class TickerData(BaseModel):
    ticker: str
    yes_bid: Optional[int] = None
    yes_ask: Optional[int] = None
    last_price: Optional[int] = None
    volume: int = 0
    open_interest: int = 0
    timestamp: datetime = Field(default_factory=datetime.utcnow)


class KalshiMarketInfo(BaseModel):
    ticker: str
    series_ticker: str
    title: str
    status: str          # "open" | "closed" | "settled"
    yes_bid: Optional[int] = None
    yes_ask: Optional[int] = None
    last_price: Optional[int] = None
    volume: int = 0
    open_interest: int = 0
    close_time: Optional[datetime] = None
    # For crypto markets: the numeric strike level
    strike: Optional[float] = None


class Position(BaseModel):
    ticker: str
    side: OrderSide
    quantity: int           # open contracts
    avg_price: float        # cents paid per contract
    realized_pnl: float = 0.0
    paper: bool = True
    opened_at: datetime = Field(default_factory=datetime.utcnow)

    @property
    def cost_basis(self) -> float:
        return self.quantity * self.avg_price

    def unrealized_pnl(self, current_mark: float) -> float:
        if self.side == OrderSide.YES:
            return self.quantity * (current_mark - self.avg_price)
        else:
            return self.quantity * ((100 - current_mark) - self.avg_price)


class Order(BaseModel):
    id: str
    ticker: str
    side: OrderSide
    order_type: OrderType
    quantity: int
    limit_price: Optional[int] = None
    filled_quantity: int = 0
    avg_fill_price: Optional[float] = None
    status: OrderStatus = OrderStatus.PENDING
    paper: bool = True
    created_at: datetime = Field(default_factory=datetime.utcnow)

    @property
    def remaining(self) -> int:
        return self.quantity - self.filled_quantity


class SignalResult(BaseModel):
    ticker: str
    action: Optional[OrderSide] = None   # None means no trade
    confidence: float = 0.0              # 0-1
    fmv: Optional[float] = None          # calculated fair value (cents)
    kalshi_mid: Optional[float] = None   # Kalshi mid price (cents)
    fmv_gap: Optional[float] = None      # fmv - kalshi_mid (+ = YES cheap)
    spot_price: Optional[float] = None
    roc: Optional[float] = None          # spot ROC %/min
    reason: str = ""


class MarketState(BaseModel):
    """Runtime state for one active Kalshi market."""
    config: MarketConfig
    active_ticker: Optional[str] = None      # current 15-min market ticker
    market_info: Optional[KalshiMarketInfo] = None
    orderbook: Optional[OrderBookSnapshot] = None
    last_signal: Optional[SignalResult] = None
    position: Optional[Position] = None
    session_pnl: float = 0.0
    session_trades: int = 0
    error: Optional[str] = None
