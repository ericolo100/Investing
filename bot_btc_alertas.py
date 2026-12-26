import json
import os
from pathlib import Path
import numpy as np
import pandas as pd
import requests
import yfinance as yf

TICKER = "BTC-USD"
ASSET_NAME = "BTC/USD"
STATE_FILE = Path("state_btc.json")

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")


def send_telegram(message: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("Faltan TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID. Mensaje no enviado:")
        print(message)
        return

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
    }
    resp = requests.post(url, json=payload, timeout=20)
    resp.raise_for_status()


def wma(series: pd.Series, period: int) -> pd.Series:
    weights = np.arange(1, period + 1)
    return series.rolling(period).apply(lambda x: np.dot(x, weights) / weights.sum(), raw=True)


def hma(series: pd.Series, period: int) -> pd.Series:
    half = int(period / 2)
    sqrt_len = int(np.sqrt(period))
    raw_hma = 2 * wma(series, half) - wma(series, period)
    return wma(raw_hma, sqrt_len)


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "in_position": False,
        "below_sma_count": 0,
        "last_bar": None,
        "last_alert_key": None,
    }


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def main() -> None:
    state = load_state()

    df = yf.download(TICKER, period="2y", interval="1d", auto_adjust=False, progress=False)
    if df is None or df.empty:
        raise RuntimeError(f"No se pudieron descargar datos de {TICKER} desde yfinance.")

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df = df.dropna(subset=["Close"]).copy()
    df["SMA200"] = df["Close"].rolling(200).mean()
    df["HMA100"] = hma(df["Close"], 100)
    df = df.dropna(subset=["SMA200", "HMA100"])

    if df.empty:
        raise RuntimeError("No hay suficientes velas diarias para calcular SMA 200 y HMA 100.")

    # Tomamos la última vela diaria cerrada (si la vela actual es de hoy UTC y está incompleta, usamos la anterior)
    now_utc = pd.Timestamp.utcnow().normalize().tz_localize(None)
    last_idx = df.index[-1]
    if getattr(last_idx, "tzinfo", None) is not None:
        last_idx_naive = last_idx.tz_convert("UTC").tz_localize(None).normalize()
    else:
        last_idx_naive = pd.Timestamp(last_idx).normalize()

    row = df.iloc[-2] if (last_idx_naive >= now_utc and len(df) >= 2) else df.iloc[-1]
    bar_date = pd.Timestamp(row.name).strftime("%Y-%m-%d")

    close = float(row["Close"])
    sma200 = float(row["SMA200"])
    hma100 = float(row["HMA100"])

    print(
        f"[{bar_date}] {ASSET_NAME} | Close={close:,.2f} | "
        f"HMA100={hma100:,.2f} | SMA200={sma200:,.2f} | in_position={state['in_position']}"
    )

    # Evitar procesar dos veces la misma vela diaria
    if state.get("last_bar") == bar_date:
        print("Vela diaria ya procesada previamente. Sin cambios.")
        return

    # Actualizar contador de cierres consecutivos bajo SMA 200
    if close < sma200:
        state["below_sma_count"] = int(state.get("below_sma_count", 0)) + 1
    else:
        state["below_sma_count"] = 0

    signal = None
    if not state["in_position"]:
        if close > hma100 and close > sma200:
            state["in_position"] = True
            signal = "BUY"
    else:
        if state["below_sma_count"] >= 2:
            state["in_position"] = False
            signal = "SELL"

    state["last_bar"] = bar_date

    if signal:
        alert_key = f"{ASSET_NAME}_{signal}_{bar_date}"
        if state.get("last_alert_key") != alert_key:
            if signal == "BUY":
                msg = (
                    f"🟠 <b>[BTC] SEÑAL DE COMPRA</b>\n"
                    f"Fecha vela: {bar_date}\n"
                    f"Cierre: <b>{close:,.2f} $</b>\n"
                    f"HMA 100: {hma100:,.2f} $\n"
                    f"SMA 200: {sma200:,.2f} $\n"
                    f"Motivo: Cierre > HMA 100 y > SMA 200."
                )
            else:
                msg = (
                    f"🟠 <b>[BTC] SEÑAL DE SALIDA</b>\n"
                    f"Fecha vela: {bar_date}\n"
                    f"Cierre: <b>{close:,.2f} $</b>\n"
                    f"SMA 200: {sma200:,.2f} $\n"
                    f"Motivo: 2 cierres consecutivos por debajo de la SMA 200."
                )
            send_telegram(msg)
            state["last_alert_key"] = alert_key

    save_state(state)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        error_msg = f"⚠️ <b>[BTC] Error en bot_btc_alertas.py</b>\n{exc}"
        print(error_msg)
        try:
            send_telegram(error_msg)
        except Exception:
            pass
        raise
