"""The shared fetch-and-backtest flow."""
from datetime import datetime, timedelta

import pandas as pd
import pytest

from src.quant.backtest import BacktestEngine
from src.quant.errors import NoHistoryError
from src.quant.strategy import Strategy, RSIStrategy
from src.services.backtest_runner import PERIOD_DAYS, STRATEGIES, run_backtest
from tests.conftest import make_ohlcv


class FakeFetcher:
    """Stands in for `StockDataFetcher`, recording how many days were asked for."""
    def __init__(self, data: pd.DataFrame, ticker: str = 'X.TW'):
        self.ticker = ticker
        self.data = data
        self.days_requested: int | None = None

    def fetch_historical_data(self, days: int) -> pd.DataFrame:
        self.days_requested = days
        return self.data


def recent_ohlcv(rows: int) -> pd.DataFrame:
    """Daily rows ending around today, so the period's start falls inside them."""
    start = (datetime.now() - timedelta(days=rows * 7 // 5)).date()
    closes = [100 + (i % 10) for i in range(rows)]
    return make_ohlcv(closes, start=str(start))


class TestRunBacktest:
    def test_no_history_raises_with_the_resolved_ticker(self):
        fetcher = FakeFetcher(pd.DataFrame(), ticker='2330.TW')

        with pytest.raises(NoHistoryError) as caught:
            run_backtest(fetcher, RSIStrategy, '1y')  # type: ignore[arg-type]

        assert caught.value.ticker == '2330.TW'

    def test_fetches_the_period_plus_the_strategy_warm_up(self):
        fetcher = FakeFetcher(recent_ohlcv(400))

        run_backtest(fetcher, RSIStrategy, '1y')  # type: ignore[arg-type]

        expected = BacktestEngine(RSIStrategy()).required_history_days(PERIOD_DAYS['1y'])
        assert fetcher.days_requested == expected

    def test_the_result_starts_at_the_period_start(self):
        fetcher = FakeFetcher(recent_ohlcv(400))

        result = run_backtest(fetcher, RSIStrategy, '6mo')  # type: ignore[arg-type]

        start = datetime.now() - timedelta(days=PERIOD_DAYS['6mo'])
        assert result.data.index[0] >= pd.Timestamp(start.date())
        assert result.ticker == 'X.TW'


@pytest.mark.parametrize("name", list(STRATEGIES))
def test_every_registered_factory_builds_a_strategy(name):
    assert isinstance(STRATEGIES[name](), Strategy)
