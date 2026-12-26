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
    raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID.")

TICKERS = [
    "TCS.NS", "INFY.NS", "HCLTECH.NS", "WIPRO.NS", "TECHM.NS",
    "SUNPHARMA.NS", "CIPLA.NS", "DRREDDY.NS", "MARUTI.NS", "M&M.NS",
    "BAJAJ-AUTO.NS", "EICHERMOT.NS", "TITAN.NS", "ULTRACEMCO.NS",
    "ASIANPAINT.NS"
]
TIMEFRAMES = ["5m", "15m"]
STATE_FILE = "signal_state.json"
VOLUME_MULTIPLIER = 1.20


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            value = json.load(f)
            return value if isinstance(value, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def prepare_data(raw):
    if raw is None or raw.empty:
        return None
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    required = ["Close", "High", "Low", "Volume"]
    if any(col not in raw.columns for col in required):
        return None
    frame = raw[required].astype(float).dropna().copy()
    frame = frame.rename(columns={"Close": "close", "High": "high", "Low": "low", "Volume": "volume"})
    if len(frame) < 80:
        return None

    close, high, low = frame.close, frame.high, frame.low
    macd = ta.trend.MACD(close, window_slow=26, window_fast=12, window_sign=9)
    frame["rsi"] = ta.momentum.RSIIndicator(close, window=14).rsi()
    frame["macd"] = macd.macd()
    frame["macd_signal"] = macd.macd_signal()
    frame["macd_hist"] = macd.macd_diff()
    frame["ema20"] = ta.trend.EMAIndicator(close, window=20).ema_indicator()
    frame["ema50"] = ta.trend.EMAIndicator(close, window=50).ema_indicator()
    frame["adx"] = ta.trend.ADXIndicator(high, low, close, window=14).adx()
    frame["volume_avg20"] = frame.volume.rolling(20).mean()
    frame = frame.dropna()
    if len(frame) < 3:
        return None

    # Exclude the latest potentially-forming interval.
    return frame.iloc[:-1].copy()


def get_signal(last, prev):
    volume_ok = last.volume >= last.volume_avg20 * VOLUME_MULTIPLIER
    adx_ok = last.adx >= 20

    buy = (
        52 <= last.rsi <= 68
        and last.rsi > prev.rsi
        and last.macd > last.macd_signal
        and last.macd_hist > 0
        and last.ema20 > last.ema50
        and last.close > last.ema20
        and adx_ok
        and volume_ok
    )
    sell = (
        32 <= last.rsi <= 48
        and last.rsi < prev.rsi
        and last.macd < last.macd_signal
        and last.macd_hist < 0
        and last.ema20 < last.ema50
        and last.close < last.ema20
        and adx_ok
        and volume_ok
    )

    # Explicitly block any contradictory result.
    if buy and not sell:
        return "BUY"
    if sell and not buy:
        return "SELL"
    return "HOLD"


def main():
    sent_state = load_state()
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
                        f"Price: {last.close:.2f} | RSI: {last.rsi:.1f} | "
                        f"ADX: {last.adx:.1f} | Volume: confirmed"
                    )
                    sent_state[key] = signature
            except Exception as exc:
                print(f"Scan error {ticker} {timeframe}: {exc}")

    if alerts:
        for start in range(0, len(alerts), 8):
            message = (
                "SHARIA ALERT - CONSERVATIVE TECHNICAL SIGNALS\n"
                "(Verify current Shariah compliance separately.)\n\n"
                + "\n\n".join(alerts[start:start+8])
            )
            response = requests.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                json={"chat_id": CHAT_ID, "text": message},
                timeout=20,
            )
            response.raise_for_status()
        print(f"Sent {len(alerts)} new signal(s).")
    else:
        print("No new BUY/SELL signals.")

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(sent_state, f, indent=2)


if __name__ == "__main__":
    main()
