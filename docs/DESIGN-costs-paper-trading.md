# 設計：回測成本與基準、模擬倉、每週績效報告

狀態：草案，等確認後才實作。分支：`feature/costs-paper-trading`。

## 目標與範圍

1. **回測加成本與基準**：`/backtest` 扣手續費與證交稅，並和同期間基準（該股買進持有、0050 或 S&P 500）並排比較，補上 CAGR、年化波動、夏普。
2. **模擬倉（paper trading）**：每天收盤後依策略算目標部位，隔天開盤成交，扣同一套成本，記錄每日淨值；`/paper` 指令查看。
3. **每週績效報告**：Bot 每週固定貼到指定頻道，和 0050 及「50% 0050 + 50% 低波動」比較。

不在這次範圍：Alpaca 等真實券商 API、多檔組合的歷史回測引擎（`PortfolioEngine`）、融券與當沖。

---

## 一、現有程式擋路的地方

| # | 問題 | 位置 | 處理 |
|---|------|------|------|
| 1 | 回測沒有成本，`Trade.profit_and_loss` 是毛利 | `quant/backtest.py`、`models/trade.py` | 成交時扣成本，`Trade` 加 `fees` 欄位，P&L 改淨額，維持「所有 P&L 加總 = 期末權益 − 初始資金」 |
| 2 | 開倉時 `shares = cash // price` 把現金全用光，扣了手續費會變負數 | `_open_position` | 股數改為扣掉手續費後買得起的最大整股 |
| 3 | 指標只有總報酬、勝率、回撤、筆數，沒有基準 | `BacktestResult` | 指標抽到 `quant/metrics.py`；結果加 `benchmarks` |
| 4 | 引擎只能單檔、全倉一筆；策略介面只回 `Signal` | `Strategy` | 模擬倉不用這個引擎，另建「目標權重」介面，舊策略用轉接器包起來 |
| 5 | `fetcher` 只給還原價；還原價會被 Yahoo 回頭改寫 | `data/fetcher.py` | 模擬倉成交與淨值用**原始價**，股利與分割另外記帳（見三之 4） |
| 6 | 沒有成分股資料，低波動策略選不出名單 | 資料庫 | 新表 `index_members`，用你手上的 `tw50_membership_spans.csv` 匯入 |
| 7 | Bot 內沒有排程；每日更新靠 cron 跑腳本 | `scripts/daily_updater.py` | 每日模擬倉也做成 cron 腳本；週報放 Bot 內的 `tasks.loop`（要能發訊息） |
| 8 | Bot 沒有「要貼到哪個頻道」的設定 | `.env` | 新增 `REPORT_CHANNEL_ID` |
| 9 | 美股沒有可用的總報酬基準：資料庫只有 `^GSPC`（指數不含股利） | `seed_stocks.py` | 種子名單加 `SPY` 當美股基準 |
| 10 | Yahoo 的 0050 還原價 2014 年前有誤 | 資料 | 基準期間早於 2014 時在結果上加註，不另外修資料 |

---

## 二、成本模型（`src/quant/costs.py`，回測與模擬倉共用）

```python
@dataclass(frozen=True)
class CostModel:
    fee_rate: float        # 手續費率，買賣都收
    min_fee: float         # 每筆最低手續費
    sell_tax_rate: float   # 賣出證交稅（含放空賣出）

    def fees(self, side: Literal["BUY", "SELL"], price: float, shares: int) -> TradeCost: ...

def cost_model_for(ticker: str) -> CostModel: ...
```

| 市場 | 手續費 | 最低 | 賣出稅 |
|------|--------|------|--------|
| 台股股票 | 0.1425% | 20 元 | 0.3% |
| 台股 ETF（代號 `00` 開頭） | 0.1425% | 20 元 | 0.1% |
| 美股 | 0 | 0 | 0 |

- 手續費四捨五入到元（台股）、分（美股），和券商帳單一致。
- 費率寫成常數集中在一處，券商折扣（例如 2.8 折）之後只改一個數字。
- 美股的 SEC/FINRA 規費金額極小，預設為 0，保留欄位。
- 零股：台股以 1 股為單位成交（盤中零股），不強制 1000 股。

## 三、回測引擎改動（`src/quant/backtest.py`、`src/models/trade.py`）

1. `_open_position` / `_close_position` 呼叫 `CostModel.fees()`，現金扣成本；`Trade` 新增 `fees`，`profit_and_loss` 改淨額，另留 `gross_profit_and_loss`。
2. `BacktestEngine(strategy, cost_model=None)`：`None` 時用 `cost_model_for(ticker)`；測試可傳零成本模型，舊測試的數字不必全改。
3. 新增 `src/quant/metrics.py`：`cagr`、`annual_volatility`、`sharpe(rf=0.01)`、`max_drawdown`，輸入都是淨值序列。`BacktestResult` 的屬性改成呼叫這裡，模擬倉和週報也用同一套。
4. 基準：`src/quant/benchmark.py` 的 `buy_and_hold(data, cost_model)` 產生同期間、同初始資金、扣進出場成本的買進持有曲線。`run_backtest` 回傳兩條：該股買進持有，以及市場基準（台股 `0050.TW`、美股 `SPY`；查詢標的本身就是基準時只算一條）。
5. 前端：`/backtest` embed 加「年化 / 夏普 / 成本合計 / 同期 0050」欄位；回測圖疊上基準虛線；HTML 報表 `summary_rows` 加同樣幾列。

## 四、模擬倉

### 1. 策略介面（`src/quant/portfolio.py`）

```python
class PortfolioStrategy(ABC):
    universe: str | None          # 例如 "0050"，None 表示固定名單
    def target_weights(self, asof: date, prices: PricePanel) -> dict[str, float]: ...
```

- 權重總和 ≤ 1，剩下是現金；**只做多**（台股模擬融券的限制太多，先不做）。
- `SignalAdapter(strategy, ticker)`：把現有的 RSI / EMA / Gated / Vote 包成單檔權重（持多 = 1，空手或放空訊號 = 0），所以現有策略不用改就能上模擬倉。
- 新策略：`LowVolTopN(n=10, lookback=252)`（當時 0050 成分中過去一年波動最低的 N 檔，等權，每月 11 號後第一個交易日再平衡）、`Blend({"0050.TW": 0.5, LowVolTopN: 0.5})`、`BuyAndHold("0050.TW")`。
- 登記在 `services/paper.py` 的 `PAPER_STRATEGIES`，和 `STRATEGIES` 同樣做法。

### 2. 下單規劃（純函式，可單獨測）

`plan_orders(positions, cash, targets, prices, cost_model, min_trade_value) -> list[Order]`

- 先賣後買；買單股數考慮手續費，不讓現金變負。
- 差額小於 `min_trade_value`（預設淨值 1%）不動，避免每天為了零頭交易。

### 3. 每日流程（`scripts/paper_daily.py`，cron 在 `daily_updater.py` 之後執行）

對每個啟用中的模擬帳戶，以資料庫裡最新交易日 T：

1. **成交**：T−1 收盤產生的待成交單，以 T 的**原始開盤價**成交，扣成本，更新持股與現金。該檔 T 沒有價格（停牌）就保留到下一個交易日，連續 5 天沒成交就取消並記原因。
2. **公司行動**：持有中的股票，用 yfinance `Ticker.actions` 取 T 的除息與分割（只查持股，次數很少）；股利入現金，分割調整股數。
3. **記淨值**：現金 + 持股 × T 原始收盤價，寫入 `paper_nav`。
4. **產生明天的單**：用到 T 為止的資料算目標權重，`plan_orders` 產生待成交單。
5. 整個帳戶在同一個交易裡寫入；同一天重跑不會重複成交（以 `paper_nav` 已有 T 判斷）。

台股與美股是不同帳戶，各自用自己市場的最新交易日，cron 可以分開排時間。

### 4. 為什麼用原始價

還原價會在每次除息後被 Yahoo 整段改寫，已成交的價格和持股就對不上了。原始價加上股利與分割記帳，才和真的帳戶一樣，也能直接和券商對帳。

### 5. 資料表（加在 `schema.sql`）

```sql
CREATE TABLE IF NOT EXISTS index_members (
    index_code TEXT NOT NULL,      -- '0050'
    ticker TEXT NOT NULL,
    from_date TEXT NOT NULL,
    until_date TEXT,               -- NULL 表示仍在指數中
    PRIMARY KEY (index_code, ticker, from_date)
);

CREATE TABLE IF NOT EXISTS paper_portfolios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    strategy TEXT NOT NULL,        -- PAPER_STRATEGIES 的 key
    params TEXT,                   -- JSON，例如 {"ticker": "2330.TW"}
    market TEXT NOT NULL,          -- 'TW' / 'US'
    initial_cash REAL NOT NULL,
    cash REAL NOT NULL,
    created_on TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS paper_positions (
    portfolio_id INTEGER NOT NULL REFERENCES paper_portfolios (id),
    ticker TEXT NOT NULL REFERENCES stocks (ticker),
    shares INTEGER NOT NULL,
    avg_cost REAL NOT NULL,        -- 含買進手續費
    PRIMARY KEY (portfolio_id, ticker)
);

CREATE TABLE IF NOT EXISTS paper_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    portfolio_id INTEGER NOT NULL REFERENCES paper_portfolios (id),
    ticker TEXT NOT NULL REFERENCES stocks (ticker),
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    shares INTEGER NOT NULL,
    signal_date TEXT NOT NULL,     -- 產生訊號的收盤日
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'FILLED', 'CANCELLED')),
    fill_date TEXT,
    fill_price REAL,
    fee REAL,
    tax REAL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS paper_cash_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    portfolio_id INTEGER NOT NULL REFERENCES paper_portfolios (id),
    ticker TEXT NOT NULL,
    date TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('DIVIDEND', 'SPLIT')),
    value REAL NOT NULL,           -- 每股股利，或分割倍數
    cash_delta REAL NOT NULL,
    UNIQUE (portfolio_id, ticker, date, kind)
);

CREATE TABLE IF NOT EXISTS paper_nav (
    portfolio_id INTEGER NOT NULL REFERENCES paper_portfolios (id),
    date TEXT NOT NULL,
    cash REAL NOT NULL,
    market_value REAL NOT NULL,
    nav REAL NOT NULL,
    PRIMARY KEY (portfolio_id, date)
);
```

`schema.sql` 全是 `CREATE TABLE IF NOT EXISTS`，現有資料庫跑一次 `init_database()` 就會補上新表，不動舊資料。

### 6. 模組切分

| 檔案 | 職責 | 依賴 |
|------|------|------|
| `src/quant/costs.py` | 成本模型 | 無 |
| `src/quant/metrics.py` | 淨值序列的績效指標 | pandas |
| `src/quant/benchmark.py` | 買進持有基準曲線 | costs |
| `src/quant/portfolio.py` | `PortfolioStrategy`、轉接器、低波動、組合策略、`plan_orders` | costs |
| `src/paper/engine.py` | 每日一步：成交 → 公司行動 → 記淨值 → 下單；純函式，輸入輸出都是資料 | quant |
| `src/paper/store.py` | 模擬倉資料表的讀寫 | database |
| `src/data/prices.py` | 多檔原始價、成分股查詢、公司行動抓取 | database、yfinance |
| `src/services/paper.py` | 串起資料、策略、引擎、儲存；`PAPER_STRATEGIES`；週報內容 | 以上 |
| `scripts/paper_daily.py` | cron 入口 | services |
| `scripts/seed_index_members.py` | 從 CSV 匯入 0050 成分歷史 | database |
| `src/cli/cli_paper.py` | 建立、停用、重設帳戶（只放終端，不開放在 Discord） | services |
| `src/bot/dc_bot.py`、`dc_bot_view.py` | `/paper`、週報排程 | services |

分析層（`quant/`、`paper/engine.py`）不碰資料庫和網路，和現在的分層一致。

### 7. Discord

- `/paper [帳戶]`：淨值、自開始報酬、同期 0050、最大回撤、持股表（股數 / 成本 / 現價 / 損益）、最近 5 筆成交，附淨值對 0050 的走勢圖。不給帳戶時列出全部帳戶的摘要。
- 帳戶的建立與重設只在終端做，避免頻道裡任何人都能清掉紀錄。

## 五、每週績效報告

- `StockBot.setup_hook` 啟動 `tasks.loop(time=週六 09:00 Asia/Taipei)`，沒設 `REPORT_CHANNEL_ID` 就不啟動並記一行日誌。
- 內容：每個模擬帳戶的本週報酬、今年以來、自開始；同期 0050 與「50% 0050 + 50% 低波動」；本週成交筆數與成本合計。用同一張圖疊三條淨值線。
- 「50% 0050 + 50% 低波動」本身就是一個模擬帳戶，比較時直接讀它的 `paper_nav`，不另外計算。
- 某帳戶本週沒有新淨值（cron 沒跑）時，報告裡標出最後更新日期，不靜靜略過。

## 六、測試（維持完全離線）

| 檔案 | 測什麼 |
|------|--------|
| `test_costs.py` | 台股股票、ETF、美股的費率；最低手續費；四捨五入；放空賣出也課稅 |
| `test_backtest.py`（改） | 有成本時 P&L 加總仍等於期末權益 − 初始；買得起的股數扣掉手續費；零成本模型下舊數字不變 |
| `test_metrics.py` | 已知序列的 CAGR、波動、夏普、回撤 |
| `test_benchmark.py` | 買進持有曲線扣進出場成本；起點對齊回測區間 |
| `test_portfolio.py` | 低波動只從當時成分股選、不看未來；`plan_orders` 先賣後買、現金不為負、小差額不交易 |
| `test_paper_engine.py` | T−1 的單在 T 開盤成交；停牌延後、5 天取消；股利入帳；分割調整股數；同日重跑不重複成交；持股等於成交加總 |
| `test_paper_store.py` | 用記憶體 SQLite 存取帳戶、單、淨值；新表加在既有 schema 上不影響舊表 |
| `test_paper_service.py` | 合成多檔資料跑 20 個交易日，淨值、成本、持股一致；週報文字在沒資料時的處理 |

公司行動的抓取用假資料替換，不連 yfinance。

## 七、實作順序（每步一個 commit，各自附測試）

1. `costs.py` + 引擎扣成本 + `metrics.py`
2. 基準曲線 + `/backtest` embed、圖表、HTML 報表
3. 資料表 + `index_members` 匯入 + 多檔原始價讀取
4. `portfolio.py`（策略介面、轉接器、低波動、組合、`plan_orders`）
5. `paper/engine.py` + `store.py` + `services/paper.py` + `scripts/paper_daily.py` + CLI
6. `/paper` 指令
7. 週報排程
8. README 與 `ARCHITECTURE.md` 更新、部署說明（cron 時間、`REPORT_CHANNEL_ID`、`SPY` 補進種子）

## 八、部署時要你自己做的事（我不會碰 bot-sg）

- `git pull` 後跑一次 `init_database()` 建新表，`scripts/seed_index_members.py` 匯入成分股。
- `seed_stocks.py` 補 `SPY` 後回補它的歷史。
- crontab 在 `daily_updater.py` 後面加 `paper_daily.py`。
- `.env` 加 `REPORT_CHANNEL_ID`，重啟 Bot。
- 用 CLI 建立想跑的帳戶，例如 0050 買進持有、低波動 10 檔、50/50 組合。

## 待你決定

- 初始資金（建議台股 100 萬元，小資金時最低手續費 20 元的影響會被放大）。
- 先跑哪幾個帳戶。
- 週報時間（草案是週六早上 9 點）。
