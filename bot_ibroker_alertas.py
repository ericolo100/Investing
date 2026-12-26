import json
import os
from datetime import datetime, timezone
import numpy as np
import pandas as pd
import requests
import yfinance as yf

STATE_FILE = "state_ibroker.json"
TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# Activos a vigilar en 1D (con fallback si el ticker de futuros no devuelve datos suficientes)
ASSETS = [
    {"key": "MNQ", "name": "Micro Nasdaq (MNQ)", "symbol": "MNQ=F", "fallback": "NQ=F", "point_value": 2.0},
    {"key": "MES", "name": "Micro S&P 500 (MES)", "symbol": "MES=F", "fallback": "ES=F", "point_value": 5.0},
]


def wma(series: pd.Series, window: int) -> pd.Series:
    weights = np.arange(1, window + 1, dtype=float)
    denom = weights.sum()
    return series.rolling(window).apply(lambda x: np.dot(x, weights) / denom, raw=True)


def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    close = df["Close"].astype(float)
    df["SMA200"] = close.rolling(200).mean()

    # HMA 100 = WMA(2 * WMA(50) - WMA(100), 10)
    raw_hma = 2.0 * wma(close, 50) - wma(close, 100)
    df["HMA100"] = wma(raw_hma, 10)
    return df


def fetch_daily_data(symbol: str, fallback: str) -> tuple[pd.DataFrame, str]:
    for ticker in (symbol, fallback):
        data = yf.download(ticker, period="3y", interval="1d", auto_adjust=False, progress=False)
        if data is not None and not data.empty:
            if isinstance(data.columns, pd.MultiIndex):
                data.columns = data.columns.get_level_values(0)
            data = data.dropna(subset=["Open", "Close"]).sort_index()
            if len(data) >= 220:
                return data, ticker
    raise RuntimeError(f"No se pudieron descargar suficientes datos diarios para {symbol} ni {fallback}.")


def send_telegram(message: str) -> None:
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("[AVISO TELEGRAM SIMULADO]\n" + message + "\n")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
    }
    resp = requests.post(url, json=payload, timeout=15)
    resp.raise_for_status()


def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def process_asset(asset: dict, state: dict) -> None:
    key = asset["key"]
    asset_state = state.get(
        key,
        {
            "in_position": False,
            "last_alert_key": None,
            "last_bar": None,
        },
    )

    df, used_ticker = fetch_daily_data(asset["symbol"], asset["fallback"])
    df = compute_indicators(df)

    last_bar_str = df.index[-1].strftime("%Y-%m-%d")
    row = df.iloc[-1]
    prev = df.iloc[-2]

    close_px = float(row["Close"])
    hma100 = float(row["HMA100"])
    sma200 = float(row["SMA200"])
    prev_close = float(prev["Close"])
    prev_sma200 = float(prev["SMA200"])

    # Evaluar señal al cierre diario (1D)
    signal = None
    if not asset_state["in_position"]:
        if close_px > hma100 and close_px > sma200:
            signal = "BUY"
    else:
        if close_px < sma200 and prev_close < prev_sma200:
            signal = "SELL"

    # Si hay señal nueva, enviar aviso por Telegram y actualizar estado
    if signal:
        alert_key = f"{last_bar_str}:{signal}"
        if asset_state["last_alert_key"] != alert_key:
            if signal == "BUY":
                asset_state["in_position"] = True
                titulo = "🟢 COMPRA (en próxima apertura)"
                detalle = "Cierre por encima de HMA 100 y SMA 200."
            else:
                asset_state["in_position"] = False
                titulo = "🔴 VENTA / SALIDA (en próxima apertura)"
                detalle = "Dos cierres consecutivos por debajo de la SMA 200."

            msg = (
                f"<b>{titulo}</b>\n"
                f"Activo: <b>{asset['name']}</b> (<code>{used_ticker}</code>)\n"
                f"Vela 1D: <code>{last_bar_str}</code>\n"
                f"Cierre: <b>{close_px:,.2f}</b>\n"
                f"HMA 100: <code>{hma100:,.2f}</code> | SMA 200: <code>{sma200:,.2f}</code>\n"
                f"Cierre previo vs SMA200: <code>{prev_close:,.2f}</code> vs <code>{prev_sma200:,.2f}</code>\n"
                f"Motivo: {detalle}\n"
                f"<i>Ejecutar manualmente en iBroker | {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}</i>"
            )
            send_telegram(msg)
            asset_state["last_alert_key"] = alert_key

    asset_state["last_bar"] = last_bar_str
    state[key] = asset_state
    print(
        f"[{last_bar_str}] {key} ({used_ticker}) | Close={close_px:,.2f} | "
        f"HMA100={hma100:,.2f} | SMA200={sma200:,.2f} | in_position={asset_state['in_position']}"
    )


def main() -> None:
    state = load_state()
    for asset in ASSETS:
        try:
            process_asset(asset, state)
        except Exception as exc:
            err_msg = f"⚠️ <b>Error en bot iBroker ({asset['key']})</b>\n<code>{exc}</code>"
            print(err_msg)
            send_telegram(err_msg)
    save_state(state)


if __name__ == "__main__":
    main()
