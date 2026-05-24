"""Entry point: load config, wire up clients, start the Textual UI + async loop."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

from src.api.client import KalshiClient
from src.markets.manager import MarketManager
from src.models import MarketConfig, TradeType
from src.ui.dashboard import ScalperApp


def _load_config() -> tuple[list[MarketConfig], dict]:
    root = Path(__file__).parent.parent
    with open(root / "config" / "markets.yaml") as f:
        raw_markets = yaml.safe_load(f)["markets"]
    with open(root / "config" / "settings.yaml") as f:
        settings = yaml.safe_load(f)
    configs = [MarketConfig(**m) for m in raw_markets]
    return configs, settings


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler("scalper.log"), logging.StreamHandler()],
    )


async def _run(manager: MarketManager, app: ScalperApp) -> None:
    await asyncio.gather(
        manager.run(),
        app.run_async(),
    )


def main() -> None:
    load_dotenv()
    configs, settings = _load_config()
    _setup_logging(settings.get("log_level", "INFO"))

    key_id = os.environ.get("KALSHI_API_KEY_ID", settings.get("kalshi", {}).get("api_key_id", ""))
    key_file = os.environ.get("KALSHI_API_KEY_FILE", settings.get("kalshi", {}).get("api_key_file", ""))
    demo = os.environ.get("KALSHI_DEMO", "false").lower() == "true"

    kalshi_cfg = settings.get("kalshi", {})
    if demo:
        base_url = kalshi_cfg.get("demo_base_url", "https://demo-api.kalshi.co/trade-api/v2")
        ws_url = kalshi_cfg.get("demo_ws_url", "wss://demo-api.kalshi.co/trade-api/ws/v2")
    else:
        base_url = kalshi_cfg.get("base_url", "https://trading-api.kalshi.com/trade-api/v2")
        ws_url = kalshi_cfg.get("ws_url", "wss://trading-api.kalshi.com/trade-api/ws/v2")

    if not key_id or not key_file:
        print("ERROR: KALSHI_API_KEY_ID and KALSHI_API_KEY_FILE must be set.")
        print("Copy .env.example → .env and fill in your credentials.")
        raise SystemExit(1)

    client = KalshiClient(key_id=key_id, key_file=key_file, base_url=base_url)

    global_tt_raw = settings.get("global_trade_type")
    global_tt = TradeType(global_tt_raw) if global_tt_raw else None

    manager = MarketManager(
        configs=configs,
        kalshi_client=client,
        ws_url=ws_url,
    )
    if global_tt:
        manager.set_global_trade_type(global_tt)

    app = ScalperApp(manager)
    # Wire UI update callback
    manager._on_update = lambda: app.call_from_thread(app._tick)

    asyncio.run(_run(manager, app))


if __name__ == "__main__":
    main()
