import json
import os
from datetime import datetime, time
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")
now = datetime.now(IST)
if now.weekday() >= 5 or not (time(9, 15) <= now.time() <= time(15, 30)):
    print("Outside NSE market hours (09:15-15:30 IST).")
    raise SystemExit(0)

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

# Same notebook watchlist. US-listed symbols may not have fresh candles
# during Indian market hours; their timestamps are shown for transparency.
TICKERS = [
    "TCS.NS", "INFY.NS", "HCLTECH.NS", "WIPRO.NS", "TECHM.NS",
    "SUNPHARMA.NS", "CIPLA.NS", "DRREDDY.NS", "MARUTI.NS", "M&M.NS",
    "BAJAJ-AUTO.NS", "EICHERMOT.NS", "TITAN.NS", "ULTRACEMCO.NS",
    "ASIANPAINT.NS", "AAPL", "MSFT", "NVDA"
]
TIMEFRAMES = ["5m", "15m"]
STATE_FILE = "pattern_state.json"

try:
    with open(STATE_FILE, encoding="utf-8") as f:
        sent = json.load(f)
except (FileNotFoundError, json.JSONDecodeError):
    sent = {}

def candle_patterns(d):
    if len(d) < 3:
        return []
    a, b = d.iloc[-2], d.iloc[-1]
    prev = d.iloc[-3]
    body = abs(b.Close - b.Open)
    rng = max(b.High - b.Low, 1e-9)
    upper = b.High - max(b.Open, b.Close)
    lower = min(b.Open, b.Close) - b.Low
    prev_body = abs(a.Close - a.Open)
    found = []

    if lower >= 2 * max(body, 1e-9) and upper <= rng * 0.25 and body <= rng * 0.35:
        found.append("Hammer")
    if upper >= 2 * max(body, 1e-9) and lower <= rng * 0.25 and body <= rng * 0.35:
        found.append("Shooting Star")
    if a.Close < a.Open and b.Close > b.Open and b.Open <= a.Close and b.Close >= a.Open and body > prev_body:
        found.append("Bullish Engulfing")
    if a.Close > a.Open and b.Close < b.Open and b.Open >= a.Close and b.Close <= a.Open and body > prev_body:
        found.append("Bearish Engulfing")
    if prev.Close < prev.Open and abs(a.Close-a.Open) <= abs(prev.Close-prev.Open)*0.35 and b.Close > b.Open and b.Close >= (prev.Open+prev.Close)/2:
        found.append("Morning Star")
    if prev.Close > prev.Open and abs(a.Close-a.Open) <= abs(prev.Close-prev.Open)*0.35 and b.Close < b.Open and b.Close <= (prev.Open+prev.Close)/2:
        found.append("Evening Star")
    if body <= rng * 0.10:
        found.append("Doji")
    return found

def chart_patterns(d):
    # Heuristic patterns from recent swing levels, not a guaranteed breakout detector.
    if len(d) < 30:
        return []
    x = d.tail(40).reset_index(drop=True)
    highs, lows = x.High, x.Low
    found = []
    peak_idx = [i for i in range(2, len(x)-2) if highs[i] >= max(highs[i-2:i+3])]
    trough_idx = [i for i in range(2, len(x)-2) if lows[i] <= min(lows[i-2:i+3])]
    last_close = float(x.Close.iloc[-1])
    tol = 0.012

    if len(peak_idx) >= 2:
        p1, p2 = peak_idx[-2], peak_idx[-1]
        if p2-p1 >= 5 and abs(float(highs[p1])-float(highs[p2]))/max(float(highs[p1]),float(highs[p2])) <= tol:
            found.append("Possible Double Top")
    if len(trough_idx) >= 2:
        p1, p2 = trough_idx[-2], trough_idx[-1]
        if p2-p1 >= 5 and abs(float(lows[p1])-float(lows[p2]))/max(float(lows[p1]),float(lows[p2])) <= tol:
            found.append("Possible Double Bottom")

    if len(peak_idx) >= 3:
        p1,p2,p3 = peak_idx[-3:]
        h1,h2,h3 = float(highs[p1]),float(highs[p2]),float(highs[p3])
        if p2-p1 >= 3 and p3-p2 >= 3 and h2 > h1*1.005 and h2 > h3*1.005 and abs(h1-h3)/max(h1,h3) <= 0.025:
            found.append("Possible Head & Shoulders")
    if len(trough_idx) >= 3:
        p1,p2,p3 = trough_idx[-3:]
        l1,l2,l3 = float(lows[p1]),float(lows[p2]),float(lows[p3])
        if p2-p1 >= 3 and p3-p2 >= 3 and l2 < l1*0.995 and l2 < l3*0.995 and abs(l1-l3)/max(l1,l3) <= 0.025:
            found.append("Possible Inverse Head & Shoulders")
    return found

alerts = []
table = []
for ticker in TICKERS:
    for tf in TIMEFRAMES:
        try:
            raw = yf.download(ticker, period="60d", interval=tf, auto_adjust=False, progress=False, threads=False)
            if raw is None or raw.empty:
                continue
            if isinstance(raw.columns, pd.MultiIndex):
                raw.columns = raw.columns.get_level_values(0)
            raw = raw.dropna(subset=["Open","High","Low","Close"])
            # Ignore the currently forming candle.
            if len(raw) < 4:
                continue
            closed = raw.iloc[:-1].copy()
            cp = candle_patterns(closed)
            ch = chart_patterns(closed)
            stamp = closed.index[-1]
            if stamp.tzinfo is None:
                stamp = stamp.tz_localize("UTC")
            stamp = stamp.tz_convert(IST)
            stamp_text = stamp.strftime("%d-%b %I:%M %p IST")
            price = float(closed.Close.iloc[-1])
            table.append(f"{ticker} | {tf} | {price:.2f} | {', '.join(cp+ch) if cp or ch else 'No pattern'}")
            if cp or ch:
                pattern_text = ", ".join(cp+ch)
                key = f"{ticker}|{tf}"
                signature = f"{stamp.isoformat()}|{pattern_text}"
                if sent.get(key) != signature:
                    bias = "BULLISH" if any(p in pattern_text for p in ["Hammer","Bullish Engulfing","Morning Star","Double Bottom","Inverse Head"]) else "BEARISH/NEUTRAL"
                    alerts.append(f"{bias} PATTERN | {ticker}\nTimeframe: {tf.upper()}\nPattern: {pattern_text}\nPrice: {price:.2f}\nCandle: {stamp_text}\nNote: Pattern detection is heuristic; wait for price/volume confirmation.")
                    sent[key] = signature
        except Exception as e:
            print(f"Scan error {ticker} {tf}: {e}")

print("PATTERN SCAN TABLE")
for line in table:
    print(line)
print(f"Scanned rows: {len(table)} | New pattern alerts: {len(alerts)}")

if alerts:
    # Telegram message length guard.
    for i in range(0, len(alerts), 8):
        msg = "SHARIA ALERT - CANDLESTICK & CHART PATTERNS\n\n" + "\n\n".join(alerts[i:i+8])
        response = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                                 json={"chat_id": CHAT_ID, "text": msg}, timeout=20)
        response.raise_for_status()
else:
    print("No new patterns detected.")

with open(STATE_FILE, "w", encoding="utf-8") as f:
    json.dump(sent, f, indent=2)
