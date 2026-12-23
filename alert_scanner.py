import json
import os
from datetime import datetime, time
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import ta
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")
now = datetime.now(IST)
if now.weekday() >= 5 or not (time(9, 15) <= now.time() <= time(15, 30)):
    print("Outside NSE market hours (09:15-15:30 IST).")
    raise SystemExit(0)

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
if not BOT_TOKEN or not CHAT_ID:
    raise RuntimeError("Missing GitHub Actions secrets TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID.")

# Technical watchlist copied from the existing notebook.
# This list is not an independent/current Shariah-compliance certification.
TICKERS = [
    "TCS.NS", "INFY.NS", "HCLTECH.NS", "WIPRO.NS", "TECHM.NS",
    "SUNPHARMA.NS", "CIPLA.NS", "DRREDDY.NS", "MARUTI.NS", "M&M.NS",
    "BAJAJ-AUTO.NS", "EICHERMOT.NS", "TITAN.NS", "ULTRACEMCO.NS",
    "ASIANPAINT.NS"
]
TIMEFRAMES = ["5m", "15m"]
STATE_FILE = "signal_state.json"

try:
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        sent_state = json.load(f)
except (FileNotFoundError, json.JSONDecodeError):
    sent_state = {}

def prepare_data(raw):
    if raw is None or raw.empty:
        return None
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    close = raw["Close"].astype(float)
    high = raw["High"].astype(float)
    low = raw["Low"].astype(float)
    macd = ta.trend.MACD(close, window_slow=26, window_fast=12, window_sign=9)
    data = pd.DataFrame({
        "close": close,
        "rsi": ta.momentum.RSIIndicator(close, window=14).rsi(),
        "macd": macd.macd(),
        "macd_signal": macd.macd_signal(),
        "macd_hist": macd.macd_diff(),
        "ema20": ta.trend.EMAIndicator(close, window=20).ema_indicator(),
        "ema50": ta.trend.EMAIndicator(close, window=50).ema_indicator(),
        "adx": ta.trend.ADXIndicator(high, low, close, window=14).adx()
    }).dropna()
    return data if len(data) >= 3 else None

def get_signal(last, prev):
    rsi_buy = 50 < last.rsi <= 75 and last.rsi > prev.rsi
    rsi_sell = 25 <= last.rsi < 50 and last.rsi < prev.rsi
    macd_buy = last.macd > last.macd_signal and last.macd_hist > 0
    macd_sell = last.macd < last.macd_signal and last.macd_hist < 0
    ema_buy = last.ema20 > last.ema50 and last.close > last.ema20
    ema_sell = last.ema20 < last.ema50 and last.close < last.ema20
    adx_buy = last.adx >= 25 and ema_buy
    adx_sell = last.adx >= 25 and ema_sell
    if sum([rsi_buy, macd_buy, ema_buy, adx_buy]) == 4:
        return "BUY"
    if sum([rsi_sell, macd_sell, ema_sell, adx_sell]) == 4:
        return "SELL"
    return "HOLD"

alerts = []
for ticker in TICKERS:
    for timeframe in TIMEFRAMES:
        try:
            raw = yf.download(
                ticker, period="60d", interval=timeframe,
                auto_adjust=True, progress=False, threads=False
            )
            data = prepare_data(raw)
            if data is None:
                print(f"No usable {timeframe} data: {ticker}")
                continue

            # Avoid evaluating the currently-forming candle.
            data = data.iloc[:-1]
            if len(data) < 2:
                continue
            last, prev = data.iloc[-1], data.iloc[-2]
            signal = get_signal(last, prev)

            candle_time = data.index[-1]
            if candle_time.tzinfo is None:
                candle_time = candle_time.tz_localize("UTC")
            candle_time = candle_time.tz_convert(IST)
            candle_text = candle_time.strftime("%d-%b-%Y %I:%M %p IST")

            key = f"{ticker}|{timeframe}"
            signature = f"{signal}|{candle_time.isoformat()}"
            if signal in ("BUY", "SELL") and sent_state.get(key) != signature:
                alerts.append(
                    f"{signal} | {ticker}\n"
                    f"Timeframe: {timeframe.upper()}\n"
                    f"Signal candle: {candle_text}\n"
                    f"Price: {last.close:.2f} | RSI: {last.rsi:.1f} | ADX: {last.adx:.1f}"
                )
                sent_state[key] = signature
        except Exception as exc:
            print(f"Scan error {ticker} {timeframe}: {exc}")

if alerts:
    message = "SHARIA ALERT - TECHNICAL SIGNALS\n(Verify current Shariah compliance separately.)\n\n" + "\n\n".join(alerts)
    response = requests.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        json={"chat_id": CHAT_ID, "text": message},
        timeout=20
    )
    response.raise_for_status()
    print(f"Sent {len(alerts)} new signal(s).")
else:
    print("No new BUY/SELL signals.")

with open(STATE_FILE, "w", encoding="utf-8") as f:
    json.dump(sent_state, f, indent=2)
