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
HISTORY_FILE = "daily_history.json"
FLAT_BUFFER_PCT = 0.25

BIAS_RANK = {
    "Wait / No Setup": -1,
    "Futures Short": 0,
    "Futures Long": 1,
    "Spot Long": 2,
}


# ---------------- STATE & HISTORY MEMORY ----------------
def load_state():
    if not os.path.exists(STATE_FILE):
        return {"date": "", "last_updated": "", "top10_syms": [], "coins": {}}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"date": "", "last_updated": "", "top10_syms": [], "coins": {}}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def load_history():
    if not os.path.exists(HISTORY_FILE):
        return []
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def save_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2)


def record_end_of_day_result(prev_state, today_results):
    """Grades yesterday's predictions (All 50 and Top 10 Only) and saves per-coin details."""
    prev_date = prev_state.get("date")
    prev_coins = prev_state.get("coins", {})
    top10_set = set(prev_state.get("top10_syms", []))
    if not prev_date or not prev_coins:
        return

    today_price_map = {r["sym"]: r["price"] for r in today_results}
    right = wrong = flat = 0
    t10_right = t10_wrong = t10_flat = 0
    details = []

    for sym, info in prev_coins.items():
        m_price = info.get("morning_price")
        m_type = info.get("morning_type")
        m_score = info.get("score")
        end_price = today_price_map.get(sym, info.get("current_price"))
        if not m_price or not end_price or not m_type or m_type == "Wait / No Setup":
            continue

        diff_pct = ((end_price - m_price) / m_price) * 100.0
        is_flat = abs(diff_pct) < FLAT_BUFFER_PCT
        is_right = (m_type == "Futures Short" and diff_pct < 0) or (m_type != "Futures Short" and diff_pct > 0)

        if is_flat:
            outcome = "Flat"
            flat += 1
            if sym in top10_set:
                t10_flat += 1
        elif is_right:
            outcome = "Right"
            right += 1
            if sym in top10_set:
                t10_right += 1
        else:
            outcome = "Wrong"
            wrong += 1
            if sym in top10_set:
                t10_wrong += 1

        details.append({
            "sym": sym,
            "type": m_type,
            "baseline_price": m_price,
            "end_price": end_price,
            "diff_pct": round(diff_pct, 2),
            "outcome": outcome,
            "score": m_score,
            "is_top10": sym in top10_set,
        })

    # Sort: Right first, then Wrong, then Flat (by strongest move)
    outcome_order = {"Right": 0, "Wrong": 1, "Flat": 2}
    details.sort(key=lambda x: (outcome_order.get(x["outcome"], 3), -abs(x["diff_pct"])))

    decided = right + wrong
    win_rate = round((right / decided) * 100.0, 1) if decided > 0 else None

    t10_decided = t10_right + t10_wrong
    t10_win_rate = round((t10_right / t10_decided) * 100.0, 1) if t10_decided > 0 else None

    history = load_history()
    # Prevent duplicate entry for the same date
    history = [h for h in history if h.get("date") != prev_date]
    history.insert(0, {
        "date": prev_date,
        "right": right,
        "wrong": wrong,
        "flat": flat,
        "total": right + wrong + flat,
        "win_rate": win_rate,
        "top10_right": t10_right,
        "top10_wrong": t10_wrong,
        "top10_flat": t10_flat,
        "top10_win_rate": t10_win_rate,
        "details": details,
    })
    save_history(history[:365])  # Keep up to 1 full year of daily grades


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


def detect_rsi_divergence(closes, lows, highs, rsis, lookback=30):
    if len(closes) < lookback + 5 or len(rsis) < lookback + 5:
        return "None"
    l_win = lows[-lookback:]
    h_win = highs[-lookback:]
    r_win = rsis[-lookback:]

    mid = lookback // 2
    l1_idx = l_win[:mid].index(min(l_win[:mid]))
    l2_idx = mid + l_win[mid:].index(min(l_win[mid:]))
    if l_win[l2_idx] < l_win[l1_idx] and r_win[l2_idx] > r_win[l1_idx] + 2.5 and r_win[l2_idx] < 45:
        return "Bullish Div (4h)"

    h1_idx = h_win[:mid].index(max(h_win[:mid]))
    h2_idx = mid + h_win[mid:].index(max(h_win[mid:]))
    if h_win[h2_idx] > h_win[h1_idx] and r_win[h2_idx] < r_win[h1_idx] - 2.5 and r_win[h2_idx] > 55:
        return "Bearish Div (4h)"

    return "None"


def find_sr_levels(candles_1d, lookback=60, window=2):
    """Finds nearest horizontal Support & Resistance from recent daily swing lows/highs."""
    recent = candles_1d[-lookback:] if len(candles_1d) > lookback else candles_1d
    highs = [c[1] for c in recent]
    lows = [c[2] for c in recent]
    price = recent[-1][3]

    pivot_lows, pivot_highs = [], []
    for i in range(window, len(recent) - window):
        if lows[i] == min(lows[i - window : i + window + 1]):
            pivot_lows.append(lows[i])
        if highs[i] == max(highs[i - window : i + window + 1]):
            pivot_highs.append(highs[i])

    supports_below = [x for x in pivot_lows if x < price]
    resistances_above = [x for x in pivot_highs if x > price]

    support = max(supports_below) if supports_below else min(lows)
    resistance = min(resistances_above) if resistances_above else max(highs)

    sup_dist_pct = abs((price - support) / price) * 100.0 if price else 999.0
    res_dist_pct = abs((resistance - price) / price) * 100.0 if price else 999.0

    return support, resistance, sup_dist_pct, res_dist_pct


def trend_label(candles, fast=10, slow=30):
    closes = [c[3] for c in candles]
    if len(closes) < 2:
        return "Flat"
    price = closes[-1]
    e_fast = ema(closes, min(fast, len(closes)))
    e_slow = ema(closes, min(slow, len(closes)))
    if price > e_fast and e_fast >= e_slow:
        return "Up"
    if price < e_fast and e_fast <= e_slow:
        return "Down"
    return "Flat"


def fmt_num(p):
    if p >= 1000:
        return f"{p:,.2f}"
    if p >= 1:
        return f"{p:.2f}"
    if p >= 0.01:
        return f"{p:.4f}"
    return f"{p:.6f}"


# ---------------- ANALYSIS & CONVICTION SCORING ----------------
def analyze_coin(sym: str):
    c4h = get_candles(sym, "4h", 120)
    c1d = get_candles(sym, "1d", 220)
    c1w = get_candles(sym, "1w", 60)
    c1m = get_candles(sym, "1M", 24)

    closes_4h = [x[3] for x in c4h]
    lows_4h = [x[2] for x in c4h]
    highs_4h = [x[1] for x in c4h]
    rsis_4h = rsi_series(closes_4h, 14)

    closes_1d = [x[3] for x in c1d]
    price = closes_1d[-1]
    prev_day = closes_1d[-2] if len(closes_1d) > 1 else price
    chg_24h = ((price - prev_day) / prev_day) * 100.0

    # D / W / M / Y trends
    t_d = trend_label(c1d, 10, 30)
    t_w = trend_label(c1w, 8, 21)
    t_m = trend_label(c1m, 3, 9)
    t_y = "Up" if len(closes_1d) >= 200 and price > closes_1d[-200] else (
        "Up" if price > closes_1d[0] else "Down"
    )

    # Daily EMAs
    e20 = ema(closes_1d, 20)
    e50 = ema(closes_1d, 50)
    e200 = ema(closes_1d, 200)
    above = [label for label, val in [("20", e20), ("50", e50), ("200", e200)] if price > val]
    ma_state = f"Above {'/'.join(above)}" if above else "Below 20/50/200"

    # Horizontal Support & Resistance (60-day daily swing pivots)
    support, resistance, sup_dist, res_dist = find_sr_levels(c1d, lookback=60, window=2)
    near_sup = sup_dist <= 2.0
    near_res = res_dist <= 2.0
    if near_sup:
        sr_note = f"NEAR SUP ({sup_dist:.1f}%)"
    elif near_res:
        sr_note = f"NEAR RES ({res_dist:.1f}%)"
    else:
        sr_note = ""

    div = detect_rsi_divergence(closes_4h, lows_4h, highs_4h, rsis_4h)

    trends = [t_d, t_w, t_m, t_y]
    up_count = trends.count("Up")
    down_count = trends.count("Down")

    if down_count >= 2 or div == "Bearish Div (4h)":
        sig_type = "Futures Short"
        entry = f"{fmt_num(price * 1.012)} – {fmt_num(price * 1.028)}"
        t1, t2, inv = fmt_num(price * 0.94), fmt_num(price * 0.88), fmt_num(price * 1.062)
    elif up_count >= 3:
        sig_type = "Spot Long"
        entry = f"{fmt_num(price * 0.985)} – {fmt_num(price * 0.997)}"
        t1, t2, inv = fmt_num(price * 1.045), fmt_num(price * 1.095), fmt_num(price * 0.955)
    else:
        sig_type = "Futures Long"
        entry = f"{fmt_num(price * 0.985)} – {fmt_num(price * 0.997)}"
        t1, t2, inv = fmt_num(price * 1.045), fmt_num(price * 1.095), fmt_num(price * 0.955)

    # High-conviction trigger for hourly alerts
    is_strong = (
        (div == "Bullish Div (4h)" and t_w == "Up")
        or (div == "Bearish Div (4h)" and t_d == "Down")
        or (abs(chg_24h) >= 6.5 and (up_count == 4 or down_count >= 3))
    )

    # Conviction score (0–110) to rank Top 10 outside Core 10
    score = 0
    if sig_type == "Spot Long":
        score += up_count * 12
        score += len(above) * 8
        if div == "Bullish Div (4h)":
            score += 25
        if near_sup:
            score += 10
    elif sig_type == "Futures Short":
        score += down_count * 12
        score += (3 - len(above)) * 8
        if div == "Bearish Div (4h)":
            score += 25
        if near_res:
            score += 10
    else:
        score += up_count * 10
        score += len(above) * 5
        if div == "Bullish Div (4h)":
            score += 20
        if near_sup:
            score += 10

    if is_strong:
        score += 15
    score += min(abs(chg_24h), 10.0)

    # Neutral filter: keep choppy, low-conviction coins out of trade signals
    if score < 45 and not is_strong:
        sig_type = "Wait / No Setup"
        entry = "—"
        t1 = t2 = inv = "—"

    return {
        "sym": sym,
        "price": price,
        "chg_24h": chg_24h,
        "trends": trends,
        "rsi": f"{rsis_4h[-1]:.1f}",
        "div": div,
        "ma": ma_state,
        "support": fmt_num(support),
        "resistance": fmt_num(resistance),
        "sr_note": sr_note,
        "near_level": near_sup or near_res,
        "type": sig_type,
        "entry": entry,
        "t1": t1,
        "t2": t2,
        "inv": inv,
        "strong": is_strong,
        "score": round(score, 1),
    }


# ---------------- NOTIFICATIONS (AUTO-CHUNKED) ----------------
def send_telegram(text: str):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    for i in range(0, len(text), 3900):
        requests.post(
            url,
            json={"chat_id": TELEGRAM_CHAT_ID, "text": text[i : i + 3900], "parse_mode": "HTML"},
            timeout=10,
        )


def send_discord(text: str):
    if not DISCORD_WEBHOOK:
        return
    clean = text.replace("<b>", "**").replace("</b>", "**")
    for i in range(0, len(clean), 1900):
        requests.post(DISCORD_WEBHOOK, json={"content": clean[i : i + 1900]}, timeout=10)


def notify(text: str):
    print(text)
    send_telegram(text)
    send_discord(text)


# ---------------- MAIN ----------------
def main():
    pt_now = datetime.now(timezone(timedelta(hours=-8)))
    today_str = pt_now.strftime("%Y-%m-%d")
    now_label = pt_now.strftime("%Y-%m-%d %I:%M %p PT")

    results = []
    for sym in COINS:
        try:
            results.append(analyze_coin(sym))
        except Exception as e:
            print(f"Skipping {sym}: {e}")
        time.sleep(0.08)  # Gentle pacing across 50 coins

    if not results:
        print("No coin data could be fetched.")
        return

    state = load_state()

    if MODE == "morning":
        # Grade yesterday's predictions into daily_history.json before resetting state.json
        record_end_of_day_result(state, results)

        # Identify Top 10 highest-conviction symbols across all 50 coins for separate grading
        top10_all = sorted(results, key=lambda x: x["score"], reverse=True)[:10]

        # Save baseline for ALL 50 coins (including morning_price, current_price & top10_syms)
        state = {
            "date": today_str,
            "last_updated": now_label,
            "top10_syms": [r["sym"] for r in top10_all],
            "coins": {
                r["sym"]: {
                    "morning_type": r["type"],
                    "last_alerted_type": r["type"],
                    "morning_price": r["price"],
                    "current_price": r["price"],
                    "score": r["score"],
                }
                for r in results
            },
        }
        save_state(state)

        # Message 1: Fixed Top 10 Core Watchlist
        core_syms = COINS[:10]
        core_set = set(core_syms)
        by_sym = {r["sym"]: r for r in results}
        core_list = [by_sym[s] for s in core_syms if s in by_sym]

        lines_core = [
            f"<b>Hourline Morning Note (1/2) — {pt_now.strftime('%b %d, %Y %I:%M %p PT')}</b>",
            f"<b>Top 10 Core Watchlist:</b>\n",
        ]
        for idx, r in enumerate(core_list, start=1):
            t_str = "/".join(x[0] for x in r["trends"])
            sr_tag = f" [{r['sr_note']}]" if r["sr_note"] else ""
            lines_core.append(
                f"<b>{idx}. {r['sym']}</b> ${fmt_num(r['price'])} ({r['chg_24h']:+.2f}%) | {r['type']}{sr_tag}\n"
                f"Trend: {t_str} | RSI: {r['rsi']} ({r['div']}) | {r['ma']}\n"
                f"S/R: Sup {r['support']} | Res {r['resistance']}\n"
                f"Entry: {r['entry']} | T1: {r['t1']} | T2: {r['t2']} | SL: {r['inv']}\n"
            )
        notify("\n".join(lines_core))

        time.sleep(1.5)

        # Message 2: Top 10 Highest-Conviction Setups (deduplicated — excludes Core 10)
        remaining = [r for r in results if r["sym"] not in core_set]
        top_conviction = sorted(remaining, key=lambda x: x["score"], reverse=True)[:10]

        lines_conv = [
            f"<b>Hourline Morning Note (2/2) — {pt_now.strftime('%b %d, %Y %I:%M %p PT')}</b>",
            f"<b>Top 10 Highest-Conviction Setups (Outside Core 10):</b>\n",
        ]
        for idx, r in enumerate(top_conviction, start=1):
            t_str = "/".join(x[0] for x in r["trends"])
            sr_tag = f" [{r['sr_note']}]" if r["sr_note"] else ""
            lines_conv.append(
                f"<b>{idx}. {r['sym']}</b> ${fmt_num(r['price'])} ({r['chg_24h']:+.2f}%) | {r['type']}{sr_tag}\n"
                f"Trend: {t_str} | RSI: {r['rsi']} ({r['div']}) | {r['ma']}\n"
                f"S/R: Sup {r['support']} | Res {r['resistance']}\n"
                f"Entry: {r['entry']} | T1: {r['t1']} | T2: {r['t2']} | SL: {r['inv']}\n"
            )
        notify("\n".join(lines_conv))
    else:
        bullish_shifts = []
        coins_state = state.get("coins", {})

        for r in results:
            sym = r["sym"]
            prev_info = coins_state.get(sym, {})
            morning_type = prev_info.get("morning_type")
            last_alerted = prev_info.get("last_alerted_type")
            morning_price = prev_info.get("morning_price")
            prev_score = prev_info.get("score")

            if morning_type:
                prev_rank = BIAS_RANK.get(last_alerted or morning_type, 0)
                curr_rank = BIAS_RANK.get(r["type"], 0)
                if curr_rank > prev_rank and r["type"] in ("Futures Long", "Spot Long"):
                    bullish_shifts.append((r, morning_type))
                    new_last_alerted = r["type"]
                else:
                    new_last_alerted = last_alerted or morning_type

                coins_state[sym] = {
                    "morning_type": morning_type,
                    "last_alerted_type": new_last_alerted,
                    "morning_price": morning_price if morning_price is not None else r["price"],
                    "current_price": r["price"],
                    "score": prev_score if prev_score is not None else r["score"],
                }
            else:
                coins_state[sym] = {
                    "morning_type": r["type"],
                    "last_alerted_type": r["type"],
                    "morning_price": r["price"],
                    "current_price": r["price"],
                    "score": r["score"],
                }

        state["last_updated"] = now_label
        state["coins"] = coins_state
        save_state(state)

        strong = [r for r in results if r["strong"]]
        at_levels = [r for r in results if r["near_level"]]

        if not bullish_shifts and not strong and not at_levels:
            print(f"Hourly check complete ({len(results)} coins): quiet.")
            return

        lines = [
            f"<b>Hourline Hourly Alert — {pt_now.strftime('%I:%M %p PT')}</b>",
            f"Scanned {len(results)} coins:\n",
        ]

        if bullish_shifts:
            lines.append("<b>BUY SHIFT DETECTED (vs. Morning Note):</b>\n")
            for r, morning_type in bullish_shifts:
                t_str = "/".join(x[0] for x in r["trends"])
                lines.append(
                    f"<b>{r['sym']} — BUY ({r['type']})</b> | Was: {morning_type}\n"
                    f"Price: ${fmt_num(r['price'])} ({r['chg_24h']:+.2f}%) | Trend: {t_str} | RSI: {r['rsi']}\n"
                    f"S/R: Sup {r['support']} | Res {r['resistance']}\n"
                    f"Entry: {r['entry']}\n"
                    f"Target 1: {r['t1']} | Target 2: {r['t2']}\n"
                    f"Stop-Loss (Inv): {r['inv']}\n"
                )

        if strong:
            lines.append("<b>Strong Signal Alerts:</b>\n")
            for r in strong:
                t_str = "/".join(x[0] for x in r["trends"])
                lines.append(
                    f"<b>{r['sym']} — {r['type']}</b> (${fmt_num(r['price'])}, {r['chg_24h']:+.2f}%)\n"
                    f"Trend: {t_str} | RSI: {r['rsi']} ({r['div']}) | {r['ma']}\n"
                    f"S/R: Sup {r['support']} | Res {r['resistance']}\n"
                    f"Entry: {r['entry']} | T1: {r['t1']} | T2: {r['t2']} | SL: {r['inv']}\n"
                )

        if at_levels:
            lines.append("<b>Key Level Proximity Alerts (within 2.0%):</b>\n")
            for r in at_levels[:10]:  # Cap at 10 so alerts stay crisp
                lines.append(
                    f"<b>{r['sym']}</b> ${fmt_num(r['price'])} — {r['sr_note']} | "
                    f"Sup {r['support']} / Res {r['resistance']} ({r['type']})"
                )

        notify("\n".join(lines))


if __name__ == "__main__":
    main()
