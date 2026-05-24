"""Signal generation: FMV model + ROC filter + entry/exit logic."""

from __future__ import annotations

import math
from collections import deque
from datetime import datetime, timezone
from typing import Optional

from src.models import MarketConfig, MarketState, OrderSide, SignalResult


def _normal_cdf(x: float) -> float:
    """Approximation of the standard normal CDF (accurate to ~1e-7)."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def calc_fmv(
    spot: float,
    strike: float,
    seconds_to_expiry: float,
    ann_vol: float,
) -> float:
    """
    Probability that crypto spot price > strike at expiry using log-normal model.
    Returns a value in [0, 100] representing cents (same scale as Kalshi prices).

    ann_vol: annualised volatility as a decimal (e.g. 0.80 for 80%).
    """
    if seconds_to_expiry <= 0:
        return 100.0 if spot > strike else 0.0
    T = seconds_to_expiry / (365.25 * 24 * 3600)
    if T <= 0 or ann_vol <= 0 or strike <= 0:
        return 50.0
    d2 = (math.log(spot / strike) - 0.5 * ann_vol ** 2 * T) / (ann_vol * math.sqrt(T))
    return _normal_cdf(d2) * 100.0


class SpotHistory:
    """Rolling window of (timestamp, price) for ROC and vol estimation."""

    def __init__(self, window_seconds: int) -> None:
        self._window = window_seconds
        self._data: deque[tuple[float, float]] = deque()

    def push(self, price: float) -> None:
        now = datetime.now(timezone.utc).timestamp()
        self._data.append((now, price))
        cutoff = now - self._window
        while self._data and self._data[0][0] < cutoff:
            self._data.popleft()

    def roc_per_min(self) -> Optional[float]:
        """% change per minute over the full window."""
        if len(self._data) < 2:
            return None
        t0, p0 = self._data[0]
        t1, p1 = self._data[-1]
        dt_min = (t1 - t0) / 60.0
        if dt_min < 0.01 or p0 == 0:
            return None
        return abs((p1 - p0) / p0 * 100.0 / dt_min)

    def realised_vol(self) -> Optional[float]:
        """Annualised realised vol from log returns."""
        pts = list(self._data)
        if len(pts) < 3:
            return None
        log_rets = []
        for i in range(1, len(pts)):
            if pts[i - 1][1] > 0:
                log_rets.append(math.log(pts[i][1] / pts[i - 1][1]))
        if len(log_rets) < 2:
            return None
        dt_span = pts[-1][0] - pts[0][0]
        if dt_span <= 0:
            return None
        # variance per second → annualise
        mean = sum(log_rets) / len(log_rets)
        var = sum((r - mean) ** 2 for r in log_rets) / (len(log_rets) - 1)
        dt_per_obs = dt_span / len(log_rets)
        ann_var = var / dt_per_obs * (365.25 * 24 * 3600)
        return math.sqrt(max(ann_var, 0))

    @property
    def latest_price(self) -> Optional[float]:
        return self._data[-1][1] if self._data else None


class SignalEngine:
    def __init__(self, config: MarketConfig) -> None:
        self.config = config
        window_sec = config.roc_window_min * 60
        self._history = SpotHistory(max(window_sec, config.vol_window_min * 60))

    def on_spot_price(self, price: float) -> None:
        self._history.push(price)

    def evaluate(self, state: MarketState) -> SignalResult:
        cfg = self.config
        ticker = state.active_ticker or cfg.ticker_series

        ob = state.orderbook
        if ob is None or ob.mid is None:
            return SignalResult(ticker=ticker, reason="no orderbook")

        spot = self._history.latest_price
        if spot is None:
            return SignalResult(ticker=ticker, reason="no spot price")

        roc = self._history.roc_per_min()
        if roc is not None and roc > cfg.roc_max:
            return SignalResult(ticker=ticker, roc=roc, reason=f"ROC {roc:.2f} > max {cfg.roc_max}")

        market_info = state.market_info
        if market_info is None or market_info.close_time is None:
            return SignalResult(ticker=ticker, reason="no market info")

        now = datetime.now(timezone.utc)
        close = market_info.close_time
        if close.tzinfo is None:
            close = close.replace(tzinfo=timezone.utc)
        secs_left = (close - now).total_seconds()

        strike = market_info.strike
        if strike is None:
            return SignalResult(ticker=ticker, reason="no strike price")

        vol = self._history.realised_vol() or 0.80  # fallback 80% ann vol
        fmv = calc_fmv(spot, strike, secs_left, vol)
        mid = ob.mid  # already in cents

        gap = fmv - mid
        abs_gap = abs(gap)

        result = SignalResult(
            ticker=ticker,
            fmv=fmv,
            kalshi_mid=mid,
            fmv_gap=gap,
            spot_price=spot,
            roc=roc,
        )

        if abs_gap < cfg.fmv_threshold:
            result.reason = f"gap {abs_gap:.1f}¢ < threshold {cfg.fmv_threshold}¢"
            return result

        if gap > 0:
            # YES is cheap on Kalshi relative to FMV
            result.action = OrderSide.YES
            result.confidence = min(abs_gap / 50.0, 1.0)
            result.reason = f"YES cheap: FMV {fmv:.1f} vs mid {mid:.1f}"
        else:
            # YES is expensive → buy NO
            result.action = OrderSide.NO
            result.confidence = min(abs_gap / 50.0, 1.0)
            result.reason = f"NO cheap: FMV {fmv:.1f} vs mid {mid:.1f}"

        return result

    def should_exit(self, state: MarketState) -> tuple[bool, str]:
        """Returns (should_exit, reason) for the current open position."""
        pos = state.position
        ob = state.orderbook
        if pos is None or ob is None or ob.mid is None:
            return False, ""

        cfg = self.config
        mid = ob.mid
        avg = pos.avg_price

        if pos.side == OrderSide.YES:
            pnl_cents = mid - avg
        else:
            # NO: profit when YES falls
            pnl_cents = (100 - mid) - avg

        if pnl_cents >= cfg.take_profit:
            return True, f"take-profit +{pnl_cents:.1f}¢"
        if pnl_cents <= -cfg.stop_loss:
            return True, f"stop-loss {pnl_cents:.1f}¢"

        market_info = state.market_info
        if market_info and market_info.close_time:
            now = datetime.now(timezone.utc)
            close = market_info.close_time
            if close.tzinfo is None:
                close = close.replace(tzinfo=timezone.utc)
            secs_left = (close - now).total_seconds()
            if secs_left < 30:
                return True, "market closing in <30s"

        return False, ""
