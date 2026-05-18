-- Trading Bot SQLite Schema
-- Enable WAL mode for better concurrent access and SD-card safety
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS trades (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    exchange          TEXT NOT NULL,
    symbol            TEXT NOT NULL,
    side              TEXT NOT NULL CHECK(side IN ('buy', 'sell')),
    order_type        TEXT NOT NULL CHECK(order_type IN ('market', 'limit')),
    quantity          REAL NOT NULL,
    price             REAL,           -- NULL for market orders until fill
    filled_price      REAL,
    status            TEXT NOT NULL CHECK(status IN ('pending', 'open', 'filled', 'cancelled', 'failed')),
    order_id          TEXT,           -- Exchange order ID (NULL for paper trades)
    is_paper          INTEGER NOT NULL DEFAULT 1 CHECK(is_paper IN (0, 1)),
    stop_loss_price   REAL,
    take_profit_price REAL,
    pnl               REAL,
    created_at        TEXT NOT NULL,
    filled_at         TEXT,
    closed_at         TEXT,
    strategy          TEXT,
    signal_data       TEXT            -- JSON blob of signals that triggered this trade
);

CREATE TABLE IF NOT EXISTS positions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol            TEXT NOT NULL UNIQUE,
    side              TEXT NOT NULL CHECK(side IN ('buy', 'sell')),
    quantity          REAL NOT NULL,
    entry_price       REAL NOT NULL,
    current_price     REAL,
    unrealized_pnl    REAL,
    stop_loss_price   REAL,
    take_profit_price REAL,
    opened_at         TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    trade_id          INTEGER REFERENCES trades(id)
);

CREATE TABLE IF NOT EXISTS ohlcv (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol    TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    open      REAL NOT NULL,
    high      REAL NOT NULL,
    low       REAL NOT NULL,
    close     REAL NOT NULL,
    volume    REAL NOT NULL,
    UNIQUE(symbol, timeframe, timestamp)
);

CREATE TABLE IF NOT EXISTS news_items (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    source                TEXT NOT NULL,
    url                   TEXT UNIQUE,
    title                 TEXT NOT NULL,
    summary               TEXT,
    published_at          TEXT,
    fetched_at            TEXT NOT NULL,
    sentiment_score       REAL,           -- -1.0 to 1.0, NULL if not yet scored
    sentiment_confidence  REAL,
    sentiment_reasoning   TEXT,
    relevant_symbols      TEXT,           -- JSON array, e.g. '["BTC","ETH"]'
    -- Classifier output (set before sentiment scoring; nullable for legacy rows)
    importance            TEXT,           -- low | normal | high | critical
    category              TEXT,           -- crypto | macro | geopolitics | regulation | other
    topics                TEXT,           -- comma-separated list of topic tags
    is_important          INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS daily_performance (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    date             TEXT UNIQUE NOT NULL,
    starting_balance REAL,
    ending_balance   REAL,
    realized_pnl     REAL,
    num_trades       INTEGER,
    num_wins         INTEGER,
    num_losses       INTEGER,
    max_drawdown     REAL,
    trading_mode     TEXT
);

-- Chief Analyst's running world-view. One row per refresh; the latest
-- non-expired row is the active thesis used by the decision gate.
CREATE TABLE IF NOT EXISTS market_theses (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at         TEXT NOT NULL,
    valid_until        TEXT NOT NULL,
    regime             TEXT NOT NULL,        -- risk_on | risk_off | mixed
    macro_stance       TEXT NOT NULL,        -- hawkish | neutral | dovish
    geopolitical_heat  REAL NOT NULL,        -- 0.0 .. 10.0
    btc_bias           REAL NOT NULL,        -- -1.0 .. +1.0
    eth_bias           REAL NOT NULL,        -- -1.0 .. +1.0
    conviction         REAL NOT NULL,        -- 0.0 .. 1.0
    narrative          TEXT NOT NULL,        -- 3-5 sentence written analyst commentary
    key_catalysts      TEXT,                 -- JSON array of catalyst strings
    key_risks          TEXT,                 -- JSON array of risk strings
    model              TEXT,                 -- Claude model id used
    input_news_count   INTEGER,              -- How many articles fed the synthesis
    trigger            TEXT                  -- "scheduled" | "critical_news" | "manual"
);

-- Audit trail of every signal evaluated by the decision gate.
-- Includes BOTH approved decisions (-> trade) and rejected ones (-> watchlist).
CREATE TABLE IF NOT EXISTS decisions (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at         TEXT NOT NULL,
    symbol             TEXT NOT NULL,
    action             TEXT NOT NULL,        -- buy | sell | hold
    approved           INTEGER NOT NULL CHECK(approved IN (0, 1)),
    aggregate_score    REAL NOT NULL,
    technical_score    REAL NOT NULL,
    sentiment_score    REAL NOT NULL,
    thesis_id          INTEGER REFERENCES market_theses(id),
    rationale          TEXT NOT NULL,        -- Plain-language explanation
    veto_reason        TEXT,                 -- Filled only when approved=0
    trade_id           INTEGER REFERENCES trades(id),
    signal_data        TEXT                  -- JSON snapshot of the TradeSignal
);

CREATE INDEX IF NOT EXISTS idx_trades_symbol     ON trades(symbol);
CREATE INDEX IF NOT EXISTS idx_trades_status     ON trades(status);
CREATE INDEX IF NOT EXISTS idx_ohlcv_lookup      ON ohlcv(symbol, timeframe, timestamp);
CREATE INDEX IF NOT EXISTS idx_news_fetched      ON news_items(fetched_at);
CREATE INDEX IF NOT EXISTS idx_news_sentiment    ON news_items(sentiment_score, fetched_at);
CREATE INDEX IF NOT EXISTS idx_theses_created    ON market_theses(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_decisions_symbol  ON decisions(symbol, created_at DESC);
-- idx_news_importance is created by the additive migration in database.py
-- (it depends on the `importance` column which may not exist on old DBs).
