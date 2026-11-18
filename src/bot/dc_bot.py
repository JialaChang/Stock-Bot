import discord
from discord.ext import commands
import os
import sys
import logging
from dotenv import load_dotenv
import asyncio

from src.services.backtest_runner import PERIOD_DAYS, STRATEGIES, load_backtest
from src.services.snapshot import load_stock
from src.quant.errors import InsufficientDataError, NoHistoryError
from src.utils.visualizer import generate_history_chart, generate_intraday_chart, generate_backtest_chart
from src.bot.dc_bot_view import send_stock_response, send_backtest_response


logger = logging.getLogger(__name__)

load_dotenv()
TOKEN = os.getenv('DISCORD_TOKEN')
# A test guild syncs commands instantly; a global sync takes about an hour
GUILD_ID = os.getenv('GUILD')
if GUILD_ID and not GUILD_ID.strip().isdecimal():
    logger.warning(f"GUILD is not a valid guild id ({GUILD_ID!r})...")
    GUILD_ID = None
GUILD = discord.Object(id=int(GUILD_ID)) if GUILD_ID else None

if not TOKEN:
    raise ValueError("DISCORD_TOKEN not found in environment variables")
if not GUILD:
    logger.info("GUILD_ID not found in environment variables")


BOT_PERIODS = ["1mo", "3mo", "6mo", "1y", "2y", "3y", "5y", "10y"]
if unknown := set(BOT_PERIODS) - PERIOD_DAYS.keys():
    raise ValueError(f"BOT_PERIODS has periods not in PERIOD_DAYS: {sorted(unknown)}")


class StockBot(commands.Bot):
    async def setup_hook(self):
        if GUILD:
            self.tree.copy_global_to(guild=GUILD)
            await self.tree.sync(guild=GUILD)
            # Drop global commands left by earlier runs, which would show up twice
            self.tree.clear_commands(guild=None)
            await self.tree.sync()
        else:
            await self.tree.sync()


intents = discord.Intents.default()
bot = StockBot(command_prefix='$', intents=intents)


@bot.event
async def on_ready():
    logger.info(f"Discord Bot Login Identity --> {bot.user}")


@bot.event
async def on_disconnect():
    logger.debug("Discord Bot Disconnected...")


@bot.event
async def on_resumed():
    logger.info("Discord Bot Reconnected.")


@bot.tree.command(name="stock", description="Enter a ticker to query info and charts (TW/US stocks and some indices only)")
async def stock_command(interaction: discord.Interaction, ticker: str):
    await interaction.response.defer()  # Discord times out after 3 seconds

    try:
        snapshot, history_data, intraday_data = await load_stock(ticker)
        stock_ticker = snapshot.ticker

        chart_jobs = [asyncio.to_thread(generate_history_chart, stock_ticker, history_data)]
        if not intraday_data.empty:
            chart_jobs.append(asyncio.to_thread(generate_intraday_chart, stock_ticker, intraday_data, snapshot.previous_close))
        buffers = await asyncio.gather(*chart_jobs)

        history_bytes = buffers[0].getvalue()
        intraday_bytes = buffers[1].getvalue() if len(buffers) > 1 else None

        await send_stock_response(interaction, snapshot, history_bytes, intraday_bytes)
        logger.info(f"Response for '{stock_ticker}' sent successfully!")

    except NoHistoryError as e:
        await interaction.followup.send(f"Could not retrieve data for `{e.ticker}`...\n> Please check that the ticker is correct, or the stock may not be in the database yet")
    except InsufficientDataError as e:
        logger.warning(f"Insufficient data for '{ticker}': {e}")
        await interaction.followup.send(f"Not enough historical data for `{ticker}`...\n> {e}")
    except Exception as e:
        logger.error(f"Error sending response for '{ticker}': {e}")
        await interaction.followup.send("An error occurred, please try again later or check that the ticker is correct...")


@bot.tree.command(name="backtest", description="Enter a ticker to run a strategy backtest and show a chart (TW/US stocks and some indices only)")
@discord.app_commands.choices(
    strategy=[discord.app_commands.Choice(name=name, value=name) for name in STRATEGIES],
    period=[discord.app_commands.Choice(name=p, value=p) for p in BOT_PERIODS]
)
async def backtest_stock(interaction: discord.Interaction, ticker: str, strategy: discord.app_commands.Choice[str], period: discord.app_commands.Choice[str]):
    await interaction.response.defer()

    try:
        stock_name, result = await load_backtest(ticker, strategy.value, period.value)
        stock_ticker = result.ticker

        chart_buffer = await asyncio.to_thread(generate_backtest_chart, stock_ticker, result)
        chart_bytes = chart_buffer.getvalue()
        chart_buffer.close()

        await send_backtest_response(interaction, result, stock_name, strategy.name, chart_bytes)
        logger.info(f"Backtest result for '{stock_ticker}' sent successfully!")

    except NoHistoryError as e:
        await interaction.followup.send(f"Could not retrieve historical data for `{e.ticker}`...\n"
                                        "> Please check that the ticker is correct, or the stock may not be in the database yet")
    except InsufficientDataError as e:
        logger.warning(f"Insufficient data to backtest '{ticker}': {e}")
        await interaction.followup.send(f"Cannot backtest `{ticker}` over {period.value}...\n> {e}")
    except Exception as e:
        logger.error(f"Error sending backtest for '{ticker}': {e}")
        await interaction.followup.send("An error occurred, please try again later or check that the ticker is correct...")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(name)s: %(message)s', stream=sys.stdout)
    try:
        logger.info("Starting Discord bot...")
        # log_handler=None: discord.py's own handler would print every record a second time
        bot.run(TOKEN, log_handler=None)
    except Exception as e:
        logger.error(f"Discord bot Error : {e}")
