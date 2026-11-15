"""Fetch a ticker's history and run a backtest over it, shared by every front end."""
import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from src.data.fetcher import StockDataFetcher
from src.models.trade import BacktestResult
from src.quant.backtest import BacktestEngine
from src.quant.errors import NoHistoryError
from src.quant.strategy import EMAStrategy, RSIStrategy, Strategy, gated_strategy, voting_strategy


logger = logging.getLogger(__name__)

# Strategies the front ends offer, by display name
STRATEGIES: dict[str, Callable[[], Strategy]] = {
    "RSI": RSIStrategy,
    "EMA": EMAStrategy,
    "Gated": gated_strategy,
    "Vote": voting_strategy,
}

# Backtest periods in calendar days
PERIOD_DAYS = {
    "1mo": 30, "2mo": 60, "3mo": 90, "4mo": 120, "5mo": 150, "6mo": 180,
    "7mo": 210, "8mo": 240, "9mo": 270, "10mo": 300, "11mo": 330, "12mo": 360,
    "1y": 365, "2y": 730, "3y": 1095, "4y": 1460, "5y": 1825,
    "6y": 2190, "7y": 2555, "8y": 2920, "9y": 3285, "10y": 3650,
    "max": 36500,
}


def run_backtest(fetcher: StockDataFetcher, make_strategy: Callable[[], Strategy], period: str) -> BacktestResult:
    """Backtest `period` (a `PERIOD_DAYS` key), fetching the warm-up on top.

    Raises `NoHistoryError` without daily data.
    """
    engine = BacktestEngine(make_strategy())
    period_days = PERIOD_DAYS[period]
    start = datetime.now() - timedelta(days=period_days)

    data = fetcher.fetch_historical_data(days=engine.required_history_days(period_days))
    if data.empty:
        logger.warning(f"Failed to retrieve data for '{fetcher.ticker}'...")
        raise NoHistoryError(fetcher.ticker)

    return engine.run(fetcher.ticker, data, start)


async def load_backtest(ticker: str, strategy: str, period: str) -> tuple[str, BacktestResult]:
    """Backtest `strategy` (a `STRATEGIES` key) off the event loop; returns the stock name too."""
    # The constructor hits SQLite too
    fetcher = await asyncio.to_thread(StockDataFetcher, ticker)
    name = await asyncio.to_thread(fetcher.fetch_stock_name)
    result = await asyncio.to_thread(run_backtest, fetcher, STRATEGIES[strategy], period)
    return name, result
