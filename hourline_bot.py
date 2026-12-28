import os
import sys
import json
import time
import requests
from datetime import datetime, timezone, timedelta

# ---------------- CONFIG ----------------
COINS = [
    "BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "TRX", "AVAX", "SHIB",
    "LINK", "DOT", "BCH", "NEAR", "LTC", "SUI", "PEPE", "UNI", "APT", "ICP",
    "FET", "ETC", "RENDER", "POL", "FIL", "ARB", "OP", "ATOM", "INJ", "IMX",
    "STX", "AAVE", "GRT", "RUNE", "SEI", "ALGO", "FTM", "SAND", "MANA", "AXS",
    "THETA", "HBAR", "VET", "EGLD", "EOS", "FLOW", "XTZ", "GALA", "CHZ", "KAVA"
]

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
DISCORD_WEBHOOK = os.getenv("DISCORD_WEBHOOK_URL", "").strip()

MODE = sys.argv[1] if len(sys.argv) > 1 else "hourly"  # "morning" or "hourly"
STATE_FILE = "state.json"

BIAS_RANK = {
    "Futures Short": 0,
    "Futures Long": 1,
    "Spot Long": 2,
}


# ---------------- STATE MEMORY ----------------
def load_state():
    if not os.path.exists(STATE_FILE):
        return {"date": "", "coins": {}}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"date": "", "coins": {}}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


# ---------------- SILENT MULTI-EXCHANGE DATA FETCHING ----------------
def fetch_klines_binance(symbol: str, interval: str, limit: int = 250):
    url = "https://data-api.binance.vision/api/v3/klines"
    params = {"symbol": f"{symbol}USDT", "interval": interval, "limit": limit}
    r = requests.get(url, params=params, timeout=8)
    r.raise_for_status()
    return [[float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5])] for x in r.json()]


def fetch_klines_okx(symbol: str, timeframe: str, limit: int = 250):
    okx_map = {"4h": "4H", "1d": "1D", "1w": "1W", "1M": "1M"}
    url = "https://www.okx.com/api/v5/market/candles"
    params = {"instId": f"{symbol}-USDT", "bar": okx_map[timeframe], "limit": min(limit, 300)}
    r = requests.get(url, params=params, timeout=8)
    r.raise_for_status()
    data = r.json().get("data", [])
    if not data:
        raise ValueError("Empty OKX data")
    data.reverse()
    return [[float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5])] for x in data]


def fetch_klines_bybit(symbol: str, timeframe: str, limit: int = 250):
    bybit_map = {"4h": "240", "1d": "D", "1w": "W", "1M": "M"}
    url = "https://api.bybit.com/v5/market/kline"
    params = {"category": "spot", "symbol": f"{symbol}USDT", "interval": bybit_map[timeframe], "limit": min(limit, 200)}
    r = requests.get(url, params=params, timeout=8)
    r.raise_for_status()
    data = r.json().get("result", {}).get("list", [])
    if not data:
        raise ValueError("Empty Bybit data")
    data.reverse()
    return [[float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5])] for x in data]


def fetch_klines_kraken(symbol: str, timeframe: str):
    kraken_sym = "XBT" if symbol == "BTC" else symbol
    kraken_map = {"4h": 240, "1d": 1440, "1w": 10080, "1M": 21600}
    url = "https://api.kraken.com/0/public/OHLC"
    params = {"pair": f"{kraken_sym}USD", "interval": kraken_map[timeframe]}
    r = requests.get(url, params=params, timeout=8)
    r.raise_for_status()
    res = r.json()
    if res.get("error"):
        raise ValueError(f"Kraken error: {res['error']}")
    result = res.get("result", {})
    key = next((k for k in result.keys() if k != "last"), None)
    if not key or not result[key]:
        raise ValueError("Empty Kraken data")
    return [[float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[6])] for x in result[key]]


def fetch_klines_coinbase(symbol: str, timeframe: str):
    cb_map = {"4h": 21600, "1d": 86400, "1w": 86400, "1M": 86400}
    url = f"https://api.exchange.coinbase.com/products/{symbol}-USD/candles"
    params = {"granularity": cb_map[timeframe]}
    r = requests.get(url, params=params, timeout=8)
    r.raise_for_status()
    rows = r.json()
    if not isinstance(rows, list) or not rows:
        raise ValueError("Empty Coinbase data")
    rows.reverse()
    return [[float(x[3]), float(x[2]), float(x[1]), float(x[4]), float(x[5])] for x in rows]


def get_candles(symbol: str, timeframe: str, limit: int = 250):
    providers = [
        lambda: fetch_klines_binance(symbol, timeframe, limit),
        lambda: fetch_klines_okx(symbol, timeframe, limit),
        lambda: fetch_klines_bybit(symbol, timeframe, limit),
        lambda: fetch_klines_kraken(symbol, timeframe),
        lambda: fetch_klines_coinbase(symbol, timeframe),
    ]
    last_err = None
    for fn in providers:
        try:
            data = fn()
            if data:
                return data
        except Exception as e:
            last_err = e
    raise last_err or RuntimeError(f"No candle data available for {symbol} ({timeframe})")


# ---------------- INDICATORS ----------------
def ema(values, period):
    if len(values) < period:
        return values[-1]
    k = 2 / (period + 1)
    e = sum(values[:period]) / period
    for v in values[period:]:
        e = v * k + e * (1 - k)
    return e


def rsi_series(closes, period=14):
    if len(closes) < period + 2:
        return [50.0] * len(closes)
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    out = [50.0] * period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        if avg_loss == 0:
            out.append(100.0)
        else:
            rs = avg_gain / avg_loss
            out.append(100.0 - (100.0 / (1.0 + rs)))
    return out


def detect_rsi_divergence(closes, lows, highs, rsis, look
