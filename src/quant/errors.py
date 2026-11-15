class InsufficientDataError(ValueError):
    """Too few usable rows. The message is shown to the user, so it should say what to do."""


class NoHistoryError(LookupError):
    """The ticker has no daily data in the database."""
    def __init__(self, ticker: str):
        super().__init__(ticker)
        self.ticker = ticker
