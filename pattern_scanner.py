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

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
if not TOKEN or not CHAT_ID:
    raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID.")

TICKERS = [
    "TCS.NS", "INFY.NS", "HCLTECH.NS", "WIPRO.NS", "TECHM.NS",
    "SUNPHARMA.NS", "CIPLA.NS", "DRREDDY.NS", "MARUTI.NS", "M&M.NS",
    "BAJAJ-AUTO.NS", "EICHERMOT.NS", "TITAN.NS", "ULTRACEMCO.NS",
    "ASIANPAINT.NS", "AAPL", "MSFT", "NVDA"
]
TIMEFRAMES = ["5m", "15m"]
STATE_FILE = "pattern_state.json"
VOLUME_MULTIPLIER = 1.20
SWING_TOLERANCE = 0.012


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            value = json.load(f)
            return value if isinstance(value, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def normalize_frame(raw):
    if raw is None or raw.empty:
        return None
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    needed = ["Open", "High", "Low", "Close", "Volume"]
    if any(col not in raw.columns for col in needed):
        return None
    frame = raw[needed].copy().dropna(subset=needed)
    # yfinance can include the still-forming candle as the final row.
    if len(frame) < 35:
        return None
    return frame.iloc[:-1].copy()


def volume_confirmed(frame):
    if len(frame) < 22:
        return False
    current_volume = float(frame.Volume.iloc[-1])
    average_volume = float(frame.Volume.iloc[-21:-1].mean())
    return average_volume > 0 and current_volume >= average_volume * VOLUME_MULTIPLIER


def candle_candidates(frame):
    """Return directional patterns on the previous candle; latest candle confirms them."""
    if len(frame) < 4:
        return [], []
    p, c = frame.iloc[-3], frame.iloc[-2]
    body = abs(float(c.Close) - float(c.Open))
    rng = max(float(c.High) - float(c.Low), 1e-9)
    upper = float(c.High) - max(float(c.Open), float(c.Close))
    lower = min(float(c.Open), float(c.Close)) - float(c.Low)
    p_body = abs(float(p.Close) - float(p.Open))
    bullish, bearish = [], []

    if lower >= 2 * max(body, 1e-9) and upper <= rng * 0.25 and body <= rng * 0.35:
        bullish.append("Hammer")
    if upper >= 2 * max(body, 1e-9) and lower <= rng * 0.25 and body <= rng * 0.35:
        bearish.append("Shooting Star")
    if p.Close < p.Open and c.Close > c.Open and c.Open <= p.Close and c.Close >= p.Open and body > p_body:
        bullish.append("Bullish Engulfing")
    if p.Close > p.Open and c.Close < c.Open and c.Open >= p.Close and c.Close <= p.Open and body > p_body:
        bearish.append("Bearish Engulfing")

    if len(frame) >= 4:
        first, middle, last = frame.iloc[-4], frame.iloc[-3], frame.iloc[-2]
        first_body = abs(float(first.Close) - float(first.Open))
        middle_body = abs(float(middle.Close) - float(middle.Open))
        if (first.Close < first.Open and middle_body <= first_body * 0.35
                and last.Close > last.Open
                and last.Close >= (float(first.Open) + float(first.Close)) / 2):
            bullish.append("Morning Star")
        if (first.Close > first.Open and middle_body <= first_body * 0.35
                and last.Close < last.Open
                and last.Close <= (float(first.Open) + float(first.Close)) / 2):
            bearish.append("Evening Star")
    return bullish, bearish


def chart_breakouts(frame):
    """Only report double tops/bottoms after a neckline close and volume confirmation."""
    x = frame.tail(60).reset_index(drop=True)
    highs, lows = x.High.astype(float), x.Low.astype(float)
    peak_idx = [i for i in range(2, len(x) - 2)
                if highs.iloc[i] >= highs.iloc[i-2:i+3].max()]
    trough_idx = [i for i in range(2, len(x) - 2)
                  if lows.iloc[i] <= lows.iloc[i-2:i+3].min()]
    close = float(x.Close.iloc[-1])
    bullish, bearish = [], []

    if len(peak_idx) >= 2:
        a, b = peak_idx[-2], peak_idx[-1]
        h1, h2 = float(highs.iloc[a]), float(highs.iloc[b])
        if b - a >= 5 and abs(h1-h2) / max(h1, h2) <= SWING_TOLERANCE:
            neckline = float(lows.iloc[a:b+1].min())
            if close < neckline:
                bearish.append("Confirmed Double Top")

    if len(trough_idx) >= 2:
        a, b = trough_idx[-2], trough_idx[-1]
        l1, l2 = float(lows.iloc[a]), float(lows.iloc[b])
        if b - a >= 5 and abs(l1-l2) / max(l1, l2) <= SWING_TOLERANCE:
            neckline = float(highs.iloc[a:b+1].max())
            if close > neckline:
                bullish.append("Confirmed Double Bottom")
    return bullish, bearish


def classify(frame):
    bullish, bearish = candle_candidates(frame)
    chart_bull, chart_bear = chart_breakouts(frame)
    bullish += chart_bull
    bearish += chart_bear

    # Never emit a directional alert when both sides are detected.
    if bool(bullish) == bool(bearish):
        return None, []
    if not volume_confirmed(frame):
        return None, []

    last = frame.iloc[-1]
    ema20 = frame.Close.ewm(span=20, adjust=False).mean().iloc[-1]
    ema50 = frame.Close.ewm(span=50, adjust=False).mean().iloc[-1]
    if bullish and float(last.Close) > float(frame.High.iloc[-2]) and ema20 > ema50:
        return "BULLISH", bullish
    if bearish and float(last.Close) < float(frame.Low.iloc[-2]) and ema20 < ema50:
        return "BEARISH", bearish
    return None, []


def send_messages(messages):
    for start in range(0, len(messages), 8):
        message = "SHARIA ALERT - CONFIRMED PATTERNS\n\n" + "\n\n".join(messages[start:start+8])
        response = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": message},
            timeout=20,
        )
        response.raise_for_status()


sent = load_state()
alerts, table = [], []
for ticker in TICKERS:
    for timeframe in TIMEFRAMES:
        try:
            raw = yf.download(
                ticker, period="60d", interval=timeframe,
                auto_adjust=False, progress=False, threads=False
            )
            frame = normalize_frame(raw)
            if frame is None:
                continue
            direction, patterns = classify(frame)
            stamp = frame.index[-1]
            if stamp.tzinfo is None:
                stamp = stamp.tz_localize("UTC")
            stamp = stamp.tz_convert(IST)
            stamp_text = stamp.strftime("%d-%b-%Y %I:%M %p IST")
            price = float(frame.Close.iloc[-1])
            table.append(f"{ticker} | {timeframe} | {price:.2f} | {direction or 'No confirmed pattern'}")
            if direction:
                key = f"{ticker}|{timeframe}"
                signature = f"{direction}|{stamp.isoformat()}|{','.join(patterns)}"
                if sent.get(key) != signature:
                    alerts.append(
                        f"{direction} PATTERN | {ticker}\n"
                        f"Timeframe: {timeframe.upper()}\n"
                        f"Confirmed: {', '.join(patterns)}\n"
                        f"Price: {price:.2f}\nCandle: {stamp_text}\n"
                        "Filters: closed candle, breakout, EMA trend and volume."
                    )
                    sent[key] = signature
        except Exception as exc:
            print(f"Scan error {ticker} {timeframe}: {exc}")

print("PATTERN SCAN TABLE")
for row in table:
    print(row)
print(f"Scanned rows: {len(table)} | New confirmed alerts: {len(alerts)}")

if alerts:
    send_messages(alerts)
else:
    print("No new confirmed patterns.")

with open(STATE_FILE, "w", encoding="utf-8") as f:
    json.dump(sent, f, indent=2)
