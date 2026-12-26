import json
import os
from datetime import datetime, time
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import ta
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")
STATE_FILE = "signal_state.json"
WATCHLIST_FILE = "shariah_watchlist.txt"
VOLUME_MULTIPLIER = 1.20


def load_watchlist():
    tickers = []
    try:
        with open(WATCHLIST_FILE, encoding="utf-8") as f:
            for line in f:
                value = line.split("#", 1)[0].strip().upper()
                if value and value.endswith(".NS"):
                    tickers.append(value)
    except FileNotFoundError:
        print(f"Missing {WATCHLIST_FILE}; no stocks will be scanned.")
    return sorted(set(tickers))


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
    frame = frame.rename(columns={
        "Close": "close", "High": "high", "Low": "low", "Volume": "volume"
    })
    if len(frame) < 230:
        return None

    close, high, low = frame.close, frame.high, frame.low
    macd = ta.trend.MACD(close, window_slow=26, window_fast=12, window_sign=9)
    frame["rsi"] = ta.momentum.RSIIndicator(close, window=14).rsi()
    frame["macd"] = macd.macd()
    frame["macd_signal"] = macd.macd_signal()
    frame["macd_hist"] = macd.macd_diff()
    frame["ema20"] = ta.trend.EMAIndicator(close, window=20).ema_indicator()
    frame["ema50"] = ta.trend.EMAIndicator(close, window=50).ema_indicator()
    frame["ema200"] = ta.trend.EMAIndicator(close, window=200).ema_indicator()
    frame["adx"] = ta.trend.ADXIndicator(high, low, close, window=14).adx()
    frame["volume_avg20"] = frame.volume.rolling(20).mean()
    frame = frame.dropna()

    # Daily bars are evaluated only after the NSE cash market has closed.
    now = datetime.now(IST)
    if now.time() < time(16, 0):
        frame = frame.iloc[:-1].copy()
    if len(frame) < 3:
        return None
    return frame


def get_signal(last, prev):
    volume_ok = last.volume >= last.volume_avg20 * VOLUME_MULTIPLIER
    trend_up = last.ema20 > last.ema50 > last.ema200
    trend_down = last.ema20 < last.ema50 < last.ema200
    adx_ok = last.adx >= 20

    buy = (
        trend_up
        and last.close > last.ema20
        and 50 <= last.rsi <= 68
        and last.rsi > prev.rsi
        and last.macd > last.macd_signal
        and last.macd_hist > 0
        and adx_ok
        and volume_ok
    )

    # SELL means consider exiting an existing delivery holding only.
    # It is never an instruction to short-sell.
    sell = (
        trend_down
        and last.close < last.ema50
        and last.rsi < 45
        and last.rsi < prev.rsi
        and last.macd < last.macd_signal
        and last.macd_hist < 0
        and adx_ok
    )

    if buy and not sell:
        return "BUY"
    if sell and not buy:
        return "SELL"
    return "HOLD"


def send_messages(messages, token, chat_id):
    for start in range(0, len(messages), 8):
        message = (
            "SHARIA ALERT - DAILY SWING (DELIVERY ONLY)\n"
            "Daily candles after market close. BUY = research delivery entry; "
            "SELL = exit existing holding only, never short.\n"
            "Watchlist is user-maintained; verify current Shariah screening yourself.\n\n"
            + "\n\n".join(messages[start:start + 8])
        )
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": message},
            timeout=20,
        )
        response.raise_for_status()


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID.")

    tickers = load_watchlist()
    if not tickers:
        print("Watchlist is empty. Add only currently Shariah-screened NSE symbols to shariah_watchlist.txt.")
        return

    sent_state = load_state()
    alerts = []

    for ticker in tickers:
        try:
            raw = yf.download(
                ticker, period="2y", interval="1d",
                auto_adjust=True, progress=False, threads=False
            )
            data = prepare_data(raw)
            if data is None:
                print(f"No usable daily data: {ticker}")
                continue

            last, prev = data.iloc[-1], data.iloc[-2]
            signal = get_signal(last, prev)
            candle_time = data.index[-1]
            if candle_time.tzinfo is not None:
                candle_time = candle_time.tz_convert(IST)
            candle_date = candle_time.strftime("%d-%b-%Y")
            price = float(last.close)
            print(f"{ticker} | 1D | {price:.2f} | {signal}")

            key = f"{ticker}|1d"
            signature = f"{signal}|{candle_date}"
            if signal in ("BUY", "SELL") and sent_state.get(key) != signature:
                alerts.append(
                    f"{signal} | {ticker}\n"
                    f"Timeframe: DAILY SWING (1D)\n"
                    f"Completed candle: {candle_date}\n"
                    f"Close: {price:.2f} | RSI: {last.rsi:.1f} | "
                    f"ADX: {last.adx:.1f} | Volume: "
                    f"{'confirmed' if last.volume >= last.volume_avg20 * VOLUME_MULTIPLIER else 'not required for exit'}"
                )
                sent_state[key] = signature
        except Exception as exc:
            print(f"Scan error {ticker}: {exc}")

    if alerts:
        send_messages(alerts, token, chat_id)
        print(f"Sent {len(alerts)} new daily swing signal(s).")
    else:
        print("No new daily swing BUY/SELL signals.")

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(sent_state, f, indent=2)


if __name__ == "__main__":
    main()
