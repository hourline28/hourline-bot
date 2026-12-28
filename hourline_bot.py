import os
import sys
import json
import requests
from datetime import datetime, timezone, timedelta

# ---------------- CONFIG ----------------
COINS = ["BTC", "ETH", "SOL", "LINK", "AVAX", "SUI", "DOGE", "XRP", "ARB", "ADA"]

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


# ---------------- DATA FETCHING ----------------
def fetch_klines_binance(symbol: str, interval: str, limit: int = 250):
    url = "https://data-api.binance.vision/api/v3/klines"
    params = {"symbol": f"{symbol}USDT", "interval": interval, "limit": limit}
    r = requests.get(url, params=params, timeout=10)
    r.raise_for_status()
    return [[float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5])] for x in r.json()]


def fetch_klines_okx(symbol: str, bar: str, limit: int = 250):
    # OKX fallback if Binance vision is blocked on runner
    url = "https://www.okx.com/api/v5/market/candles"
    params = {"instId": f"{symbol}-USDT", "bar": bar, "limit": min(limit, 300)}
    r = requests.get(url, params=params, timeout=10)
    r.raise_for_status()
    data = r.json().get("data", [])
    data.reverse()  # oldest -> newest
    return [[float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5])] for x in data]


def get_candles(symbol: str, timeframe: str, limit: int = 250):
    okx_map = {"4h": "4H", "1d": "1D", "1w": "1W", "1M": "1M"}
    try:
        return fetch_klines_binance(symbol, timeframe, limit), "Binance"
    except Exception:
        return fetch_klines_okx(symbol, okx_map[timeframe], limit), "OKX"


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
    """Simple recent pivot divergence check on the last `lookback` candles."""
    if len(closes) < lookback + 5 or len(rsis) < lookback + 5:
        return "None"
    l_win = lows[-lookback:]
    h_win = highs[-lookback:]
    r_win = rsis[-lookback:]

    mid = lookback // 2
    # Bullish divergence: lower low in price, higher low in RSI
    l1_idx = l_win[:mid].index(min(l_win[:mid]))
    l2_idx = mid + l_win[mid:].index(min(l_win[mid:]))
    if l_win[l2_idx] < l_win[l1_idx] and r_win[l2_idx] > r_win[l1_idx] + 2.5 and r_win[l2_idx] < 45:
        return "Bullish Div (4h)"

    # Bearish divergence: higher high in price, lower high in RSI
    h1_idx = h_win[:mid].index(max(h_win[:mid]))
    h2_idx = mid + h_win[mid:].index(max(h_win[mid:]))
    if h_win[h2_idx] > h_win[h1_idx] and r_win[h2_idx] < r_win[h1_idx] - 2.5 and r_win[h2_idx] > 55:
        return "Bearish Div (4h)"

    return "None"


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
    return f"{p:.3f}"


# ---------------- ANALYSIS ----------------
def analyze_coin(sym: str):
    c4h, src = get_candles(sym, "4h", 120)
    c1d, _ = get_candles(sym, "1d", 220)
    c1w, _ = get_candles(sym, "1w", 60)
    c1m, _ = get_candles(sym, "1M", 24)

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

    div = detect_rsi_divergence(closes_4h, lows_4h, highs_4h, rsis_4h)

    # Signal classification & strength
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

    return {
        "sym": sym,
        "source": src,
        "price": price,
        "chg_24h": chg_24h,
        "trends": trends,
        "rsi": f"{rsis_4h[-1]:.1f}",
        "div": div,
        "ma": ma_state,
        "type": sig_type,
        "entry": entry,
        "t1": t1,
        "t2": t2,
        "inv": inv,
        "strong": is_strong,
    }


# ---------------- NOTIFICATIONS ----------------
def send_telegram(text: str):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    requests.post(
        url,
        json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"},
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
    pt_now = datetime.now(timezone(timedelta(hours=-8)))  # PST (adjust to -7 for PDT if desired)
    today_str = pt_now.strftime("%Y-%m-%d")
    results = [analyze_coin(s) for s in COINS]
    state = load_state()

    if MODE == "morning":
        # Save morning baseline for every coin
        state = {
            "date": today_str,
            "coins": {
                r["sym"]: {
                    "morning_type": r["type"],
                    "last_alerted_type": r["type"],
                }
                for r in results
            },
        }
        save_state(state)

        lines = [
            f"<b>Hourline Morning Note — {pt_now.strftime('%b %d, %Y %I:%M %p PT')}</b>",
            "Multi-timeframe scan (D / W / M / Y) + 4h RSI Div + Daily EMA:\n",
        ]
        for r in results:
            t_str = "/".join(x[0] for x in r["trends"])
            lines.append(
                f"<b>{r['sym']}</b> ${fmt_num(r['price'])} ({r['chg_24h']:+.2f}%) | {r['type']}\n"
                f"Trend: {t_str} | RSI: {r['rsi']} ({r['div']}) | {r['ma']}\n"
                f"Entry: {r['entry']} | T1: {r['t1']} | T2: {r['t2']} | Inv (SL): {r['inv']}\n"
            )
        notify("\n".join(lines))
    else:
        # Check for bullish shifts compared to the morning baseline
        bullish_shifts = []
        state_changed = False
        coins_state = state.get("coins", {})

        for r in results:
            sym = r["sym"]
            prev_info = coins_state.get(sym, {})
            morning_type = prev_info.get("morning_type")
            last_alerted = prev_info.get("last_alerted_type")

            if morning_type:
                prev_rank = BIAS_RANK.get(last_alerted or morning_type, 0)
                curr_rank = BIAS_RANK.get(r["type"], 0)
                # Alert if bias upgraded to a more bullish signal (e.g. Short -> Long, or Futures Long -> Spot Long)
                if curr_rank > prev_rank and r["type"] in ("Futures Long", "Spot Long"):
                    bullish_shifts.append((r, morning_type))
                    coins_state[sym] = {
                        "morning_type": morning_type,
                        "last_alerted_type": r["type"],
                    }
                    state_changed = True
            else:
                # First time seeing this coin without a morning snapshot
                coins_state[sym] = {
                    "morning_type": r["type"],
                    "last_alerted_type": r["type"],
                }
                state_changed = True

        if state_changed:
            state["coins"] = coins_state
            save_state(state)

        strong = [r for r in results if r["strong"]]

        if not bullish_shifts and not strong:
            print("Hourly check complete: quiet (no bullish shifts or strong signals).")
            return

        lines = [
            f"<b>Hourline Hourly Alert — {pt_now.strftime('%I:%M %p PT')}</b>\n"
        ]

        if bullish_shifts:
            lines.append("<b>BUY SHIFT DETECTED (vs. Morning Note):</b>\n")
            for r, morning_type in bullish_shifts:
                t_str = "/".join(x[0] for x in r["trends"])
                lines.append(
                    f"<b>{r['sym']} — BUY ({r['type']})</b> | Was: {morning_type}\n"
                    f"Price: ${fmt_num(r['price'])} ({r['chg_24h']:+.2f}%) | Trend: {t_str} | RSI: {r['rsi']}\n"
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
                    f"Entry: {r['entry']} | T1: {r['t1']} | T2: {r['t2']} | Inv (SL): {r['inv']}\n"
                )

        notify("\n".join(lines))


if __name__ == "__main__":
    main()
