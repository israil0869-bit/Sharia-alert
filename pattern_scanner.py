import json
import os
from datetime import datetime, time
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")
STATE_FILE = "pattern_state.json"
WATCHLIST_FILE = "shariah_watchlist.txt"
VOLUME_MULTIPLIER = 1.20
SWING_TOLERANCE = 0.012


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
    frame = raw[needed].astype(float).dropna().copy()
    if len(frame) < 230:
        return None

    now = datetime.now(IST)
    if now.time() < time(16, 0):
        frame = frame.iloc[:-1].copy()
    return frame if len(frame) >= 60 else None


def volume_confirmed(frame):
    if len(frame) < 22:
        return False
    current_volume = float(frame.Volume.iloc[-1])
    average_volume = float(frame.Volume.iloc[-21:-1].mean())
    return average_volume > 0 and current_volume >= average_volume * VOLUME_MULTIPLIER


def candle_candidates(frame):
    if len(frame) < 5:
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
    x = frame.tail(120).reset_index(drop=True)
    highs, lows = x.High.astype(float), x.Low.astype(float)
    peak_idx = [i for i in range(2, len(x) - 2)
                if highs.iloc[i] >= highs.iloc[i - 2:i + 3].max()]
    trough_idx = [i for i in range(2, len(x) - 2)
                  if lows.iloc[i] <= lows.iloc[i - 2:i + 3].min()]
    close = float(x.Close.iloc[-1])
    bullish, bearish = [], []

    if len(peak_idx) >= 2:
        a, b = peak_idx[-2], peak_idx[-1]
        h1, h2 = float(highs.iloc[a]), float(highs.iloc[b])
        if b - a >= 5 and abs(h1 - h2) / max(h1, h2) <= SWING_TOLERANCE:
            neckline = float(lows.iloc[a:b + 1].min())
            if close < neckline:
                bearish.append("Confirmed Double Top")

    if len(trough_idx) >= 2:
        a, b = trough_idx[-2], trough_idx[-1]
        l1, l2 = float(lows.iloc[a]), float(lows.iloc[b])
        if b - a >= 5 and abs(l1 - l2) / max(l1, l2) <= SWING_TOLERANCE:
            neckline = float(highs.iloc[a:b + 1].max())
            if close > neckline:
                bullish.append("Confirmed Double Bottom")
    return bullish, bearish


def classify(frame):
    bullish, bearish = candle_candidates(frame)
    chart_bull, chart_bear = chart_breakouts(frame)
    bullish += chart_bull
    bearish += chart_bear

    if bool(bullish) == bool(bearish) or not volume_confirmed(frame):
        return None, []

    close = frame.Close.astype(float)
    ema20 = close.ewm(span=20, adjust=False).mean()
    ema50 = close.ewm(span=50, adjust=False).mean()
    ema200 = close.ewm(span=200, adjust=False).mean()
    last, previous = frame.iloc[-1], frame.iloc[-2]

    if bullish and float(last.Close) > float(previous.High) and ema20.iloc[-1] > ema50.iloc[-1] > ema200.iloc[-1]:
        return "BULLISH", bullish
    if bearish and float(last.Close) < float(previous.Low) and ema20.iloc[-1] < ema50.iloc[-1] < ema200.iloc[-1]:
        return "BEARISH", bearish
    return None, []


def send_messages(messages, token, chat_id):
    for start in range(0, len(messages), 8):
        message = (
            "SHARIA ALERT - DAILY SWING PATTERNS (DELIVERY ONLY)\n"
            "BEARISH means review/exit an existing holding only, never short-sell.\n"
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

    sent = load_state()
    alerts, table = [], []
    for ticker in tickers:
        try:
            raw = yf.download(
                ticker, period="2y", interval="1d",
                auto_adjust=False, progress=False, threads=False
            )
            frame = normalize_frame(raw)
            if frame is None:
                continue

            direction, patterns = classify(frame)
            stamp = frame.index[-1]
            if stamp.tzinfo is not None:
                stamp = stamp.tz_convert(IST)
            stamp_text = stamp.strftime("%d-%b-%Y")
            price = float(frame.Close.iloc[-1])
            table.append(f"{ticker} | 1D | {price:.2f} | {direction or 'No confirmed pattern'}")

            if direction:
                key = f"{ticker}|1d"
                signature = f"{direction}|{stamp.isoformat()}|{','.join(patterns)}"
                if sent.get(key) != signature:
                    alerts.append(
                        f"{direction} PATTERN | {ticker}\n"
                        f"Timeframe: DAILY SWING (1D)\n"
                        f"Confirmed: {', '.join(patterns)}\n"
                        f"Close: {price:.2f}\nCompleted candle: {stamp_text}\n"
                        "Filters: closed daily candle, EMA20/50/200 trend, breakout and volume."
                    )
                    sent[key] = signature
        except Exception as exc:
            print(f"Scan error {ticker}: {exc}")

    print("DAILY SWING PATTERN SCAN")
    for row in table:
        print(row)
    print(f"Scanned: {len(table)} | New pattern alerts: {len(alerts)}")

    if alerts:
        send_messages(alerts, token, chat_id)
    else:
        print("No new confirmed daily swing patterns.")

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(sent, f, indent=2)


if __name__ == "__main__":
    main()
