"""Textual TUI dashboard for the Kalshi scalper.

Layout:
  ┌── Header bar: global controls (paper/live, pause, sell-all, quit) ──────┐
  ├── Market grid (7 panels, each with P&L, signal, toggles) ───────────────┤
  ├── Order book (selected market)  │  Activity log ────────────────────────┤
  └── Manual order bar ─────────────────────────────────────────────────────┘
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Optional

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, ScrollableContainer, Vertical
from textual.reactive import reactive
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    Select,
    Static,
    Switch,
)

from src.markets.manager import MarketManager
from src.models import (
    MarketState,
    OrderSide,
    OrderType,
    TradeType,
    TradingMode,
)


# ── helpers ──────────────────────────────────────────────────────────────────

def _fmt_pnl(val: float) -> str:
    sign = "+" if val >= 0 else ""
    color = "green" if val >= 0 else "red"
    return f"[{color}]{sign}{val:.2f}[/{color}]"


def _fmt_cents(val: Optional[float]) -> str:
    if val is None:
        return "—"
    return f"{val:.0f}¢"


def _fmt_price(val: Optional[float]) -> str:
    if val is None:
        return "—"
    return f"${val:,.2f}"


# ── Market panel ─────────────────────────────────────────────────────────────

class MarketPanel(Static):
    """One card per market showing live state + per-market toggles."""

    DEFAULT_CSS = """
    MarketPanel {
        border: solid $primary;
        padding: 0 1;
        height: auto;
        min-height: 12;
        min-width: 26;
    }
    MarketPanel.selected {
        border: double $accent;
    }
    """

    def __init__(self, state: MarketState, **kwargs) -> None:
        super().__init__(**kwargs)
        self._state = state
        self._series = state.config.ticker_series

    @property
    def series(self) -> str:
        return self._series

    def refresh_state(self, state: MarketState) -> None:
        self._state = state
        self._render_content()

    def _render_content(self) -> None:
        cfg = self._state.config
        ob = self._state.orderbook
        sig = self._state.last_signal
        pos = self._state.position

        bid = _fmt_cents(ob.best_bid if ob else None)
        ask = _fmt_cents(ob.best_ask if ob else None)
        mid = _fmt_cents(ob.mid if ob else None)
        spread = f"{ob.spread}¢" if ob and ob.spread is not None else "—"

        mode_label = "AUTO" if cfg.trading_mode == TradingMode.AUTO else "MANUAL"
        type_label = "[red]LIVE[/red]" if cfg.trade_type == TradeType.LIVE else "[cyan]PAPER[/cyan]"

        action_str = "—"
        if sig and sig.action:
            color = "green" if sig.action == OrderSide.YES else "red"
            action_str = f"[{color}]{sig.action.value.upper()}[/{color}] ({sig.fmv_gap:+.1f}¢)"

        pos_str = "—"
        if pos:
            upnl = pos.unrealized_pnl(ob.mid if ob else None) / 100.0 if ob else 0.0
            pos_str = f"{pos.side.value.upper()} x{pos.quantity} {_fmt_pnl(upnl)}"

        pnl_str = _fmt_pnl(self._state.session_pnl)
        trades = self._state.session_trades
        error = self._state.error

        lines = [
            f"[bold]{cfg.name}[/bold] {type_label} [{mode_label}]",
            f"Bid {bid}  Ask {ask}  Mid {mid}  Spr {spread}",
            f"Signal: {action_str}",
            f"Position: {pos_str}",
            f"Session P&L: {pnl_str}  Trades: {trades}",
        ]
        if error:
            lines.append(f"[red]ERR: {error[:30]}[/red]")

        self.update("\n".join(lines))


# ── Order book display ───────────────────────────────────────────────────────

class OrderBookPanel(Static):
    DEFAULT_CSS = """
    OrderBookPanel {
        border: solid $primary;
        height: 20;
        padding: 0 1;
    }
    """

    def refresh_ob(self, state: MarketState, depth: int = 8) -> None:
        ob = state.orderbook
        name = state.config.name
        if ob is None:
            self.update(f"[dim]Order Book — {name}: no data[/dim]")
            return

        header = f"[bold]Order Book — {name}[/bold]  (seq {ob.sequence})\n"
        lines = [header]
        lines.append(f"{'Qty':>6}  {'Ask':>5}")
        lines.append("─" * 16)
        asks = list(reversed(ob.yes_asks[:depth]))
        for lvl in asks:
            lines.append(f"[red]{lvl.quantity:>6}[/red]  [red]{lvl.price:>3}¢[/red]")
        mid = ob.mid
        if mid is not None:
            lines.append(f"{'—':>6}  [bold]{mid:>4.1f}¢[/bold] mid")
        lines.append("─" * 16)
        for lvl in ob.yes_bids[:depth]:
            lines.append(f"[green]{lvl.quantity:>6}[/green]  [green]{lvl.price:>3}¢[/green]")
        lines.append(f"{'Qty':>6}  {'Bid':>5}")

        self.update("\n".join(lines))


# ── Activity log ─────────────────────────────────────────────────────────────

class ActivityLog(ScrollableContainer):
    DEFAULT_CSS = """
    ActivityLog {
        border: solid $primary;
        height: 20;
        padding: 0 1;
    }
    """
    MAX_LINES = 200

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._lines: list[str] = []

    def add(self, msg: str) -> None:
        ts = datetime.utcnow().strftime("%H:%M:%S")
        self._lines.append(f"[dim]{ts}[/dim] {msg}")
        if len(self._lines) > self.MAX_LINES:
            self._lines.pop(0)
        self.refresh_content()

    def refresh_content(self) -> None:
        try:
            existing = self.query_one("#log_inner", Static)
            existing.update("\n".join(self._lines[-50:]))
        except Exception:
            pass

    def compose(self) -> ComposeResult:
        yield Static("", id="log_inner")


# ── Manual order bar ─────────────────────────────────────────────────────────

class ManualOrderBar(Horizontal):
    DEFAULT_CSS = """
    ManualOrderBar {
        height: 5;
        border: solid $primary;
        padding: 0 1;
        align: left middle;
    }
    ManualOrderBar Label { margin: 0 1; }
    ManualOrderBar Select { width: 10; }
    ManualOrderBar Input { width: 10; }
    ManualOrderBar Button { margin: 0 1; }
    """

    def compose(self) -> ComposeResult:
        yield Label("Manual:")
        yield Select(
            [("YES", "yes"), ("NO", "no")],
            value="yes",
            id="manual_side",
        )
        yield Select(
            [("Market", "market"), ("Limit", "limit")],
            value="market",
            id="manual_type",
        )
        yield Input(placeholder="Qty", id="manual_qty", value="10")
        yield Input(placeholder="Limit¢", id="manual_price")
        yield Button("Buy/Sell", id="manual_submit", variant="primary")
        yield Button("Close All", id="close_all", variant="error")


# ── Main App ─────────────────────────────────────────────────────────────────

class ScalperApp(App):
    TITLE = "Kalshi Crypto Scalper"
    CSS = """
    Screen { layout: vertical; }

    #market_grid {
        layout: grid;
        grid-size: 4;
        grid-gutter: 1;
        height: auto;
        padding: 1;
    }

    #bottom_row {
        height: 22;
        layout: horizontal;
    }

    #ob_panel { width: 2fr; }
    #log_panel { width: 3fr; }

    #global_controls {
        height: 4;
        layout: horizontal;
        padding: 0 1;
        border: solid $primary;
        align: left middle;
    }
    #global_controls Label { margin: 0 1; }
    #global_controls Switch { margin: 0 2; }
    #global_controls Button { margin: 0 1; }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("p", "toggle_global_paper", "Global Paper"),
        Binding("s", "sell_all", "Sell All"),
    ]

    def __init__(self, manager: MarketManager, **kwargs) -> None:
        super().__init__(**kwargs)
        self._manager = manager
        self._selected_series: Optional[str] = None
        self._panels: dict[str, MarketPanel] = {}
        self._ob_panel: Optional[OrderBookPanel] = None
        self._log: Optional[ActivityLog] = None
        self._paused = False

    def compose(self) -> ComposeResult:
        yield Header()

        with Horizontal(id="global_controls"):
            yield Label("Global:")
            yield Button("All PAPER", id="btn_all_paper", variant="default")
            yield Button("All LIVE", id="btn_all_live", variant="warning")
            yield Button("Sell ALL", id="btn_sell_all", variant="error")
            yield Button("⏸ Pause", id="btn_pause")
            yield Label("", id="balance_label")

        with Container(id="market_grid"):
            for series, market in self._manager.markets.items():
                panel = MarketPanel(market.state, id=f"panel_{series}")
                self._panels[series] = panel
                yield panel

        with Horizontal(id="bottom_row"):
            ob = OrderBookPanel(id="ob_panel")
            self._ob_panel = ob
            yield ob

            log_panel = ActivityLog(id="log_panel")
            self._log = log_panel
            yield log_panel

        yield ManualOrderBar(id="manual_bar")
        yield Footer()

    def on_mount(self) -> None:
        # Start a background refresh tick
        self.set_interval(0.5, self._tick)
        # Select first market by default
        first = next(iter(self._manager.markets), None)
        if first:
            self._select_market(first)
        self._log_msg("Scalper started — all markets in PAPER mode")

    def _tick(self) -> None:
        for series, market in self._manager.markets.items():
            panel = self._panels.get(series)
            if panel:
                panel.refresh_state(market.state)
        if self._selected_series and self._ob_panel:
            m = self._manager.markets.get(self._selected_series)
            if m:
                self._ob_panel.refresh_ob(m.state)

    def _select_market(self, series: str) -> None:
        if self._selected_series:
            old_panel = self._panels.get(self._selected_series)
            if old_panel:
                old_panel.remove_class("selected")
        self._selected_series = series
        new_panel = self._panels.get(series)
        if new_panel:
            new_panel.add_class("selected")
        if self._ob_panel:
            m = self._manager.markets.get(series)
            if m:
                self._ob_panel.refresh_ob(m.state)

    def on_market_panel_click(self, event) -> None:
        # Find which panel was clicked
        for series, panel in self._panels.items():
            if event.widget is panel or panel in event.widget.ancestors:
                self._select_market(series)
                break

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id

        if btn_id == "btn_all_paper":
            self._manager.set_global_trade_type(TradeType.PAPER)
            self._log_msg("Global → PAPER mode")

        elif btn_id == "btn_all_live":
            self._manager.set_global_trade_type(TradeType.LIVE)
            self._log_msg("[red]Global → LIVE mode[/red]")

        elif btn_id == "btn_sell_all":
            asyncio.create_task(self._do_sell_all())

        elif btn_id == "btn_pause":
            self._paused = not self._paused
            label = "▶ Resume" if self._paused else "⏸ Pause"
            event.button.label = label
            self._log_msg("Auto-trading paused" if self._paused else "Auto-trading resumed")
            for m in self._manager.markets.values():
                if self._paused:
                    m.set_trading_mode(TradingMode.MANUAL)
                else:
                    m.set_trading_mode(m.config.trading_mode)

        elif btn_id == "manual_submit":
            asyncio.create_task(self._do_manual_order())

        elif btn_id == "close_all":
            if self._selected_series:
                m = self._manager.markets.get(self._selected_series)
                if m:
                    asyncio.create_task(m.close_all())
                    self._log_msg(f"Close all — {m.config.name}")

    async def _do_sell_all(self) -> None:
        await self._manager.close_all_positions()
        self._log_msg("[red]Sell ALL positions executed[/red]")

    async def _do_manual_order(self) -> None:
        if not self._selected_series:
            return
        market = self._manager.markets.get(self._selected_series)
        if not market:
            return
        try:
            side_val = self.query_one("#manual_side", Select).value
            type_val = self.query_one("#manual_type", Select).value
            qty_str = self.query_one("#manual_qty", Input).value.strip()
            price_str = self.query_one("#manual_price", Input).value.strip()
        except Exception:
            return

        try:
            qty = int(qty_str) if qty_str else 0
        except ValueError:
            qty = 0
        if qty <= 0:
            self._log_msg("[red]Invalid quantity[/red]")
            return

        side = OrderSide.YES if side_val == "yes" else OrderSide.NO
        otype = OrderType.MARKET if type_val == "market" else OrderType.LIMIT
        limit_price = None
        if otype == OrderType.LIMIT and price_str:
            try:
                limit_price = int(float(price_str))
            except ValueError:
                self._log_msg("[red]Invalid limit price[/red]")
                return

        await market.manual_buy(side, qty, otype, limit_price)
        self._log_msg(
            f"Manual {side.value.upper()} {qty} {market.config.name} "
            f"[{otype.value}{'@'+str(limit_price)+'¢' if limit_price else ''}]"
        )

    def action_toggle_global_paper(self) -> None:
        self._manager.set_global_trade_type(TradeType.PAPER)
        self._log_msg("Shortcut: Global → PAPER")

    def action_sell_all(self) -> None:
        asyncio.create_task(self._do_sell_all())

    def _log_msg(self, msg: str) -> None:
        if self._log:
            self._log.add(msg)
