import json
import os
import numpy as np
import pandas as pd
import requests
import yfinance as yf

STATE_FILE = "bot_state.json"
CSV_FALLBACK = "Futuros del Índice S&P 500 - Históricos.csv"


def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "in_position": False,
        "entry_price": 0.0,
        "entry_date": None,
        "current_nano_eq": 2,
        "prev_nano_eq": 2,
        "cumulative_profit": 0.0,
        "last_processed_date": None,
    }


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def send_telegram(message: str) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("Aviso: faltan TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID.")
        print(message)
        return

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = requests.post(
        url,
        json={"chat_id": chat_id, "text": message, "parse_mode": "HTML"},
        timeout=20,
    )
    resp.raise_for_status()


def load_investing_csv(path: str) -> pd.DataFrame:
    df = pd.read_csv(path, encoding="utf-8-sig")
    df["Date"] = pd.to_datetime(df["Fecha"], format="%d.%m.%Y")
    df["Close"] = (
        df["Último"]
        .astype(str)
        .str.replace(".", "", regex=False)
        .str.replace(",", ".", regex=False)
        .astype(float)
    )
    return df.sort_values("Date").drop_duplicates("Date").set_index("Date")[["Close"]]


def load_prices() -> pd.DataFrame:
    try:
        df = yf.download("ES=F", period="2y", interval="1d", auto_adjust=True, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        if not df.empty and "Close" in df.columns:
            out = df[["Close"]].dropna().copy()
            out.index = pd.to_datetime(out.index).tz_localize(None)
            return out.sort_index()
    except Exception as exc:
        print(f"Fallo yfinance ({exc}), usando CSV local si existe.")

    if os.path.exists(CSV_FALLBACK):
        return load_investing_csv(CSV_FALLBACK)
    raise RuntimeError("No se pudieron cargar datos diarios de ES=F.")


def wma(series: pd.Series, length: int) -> pd.Series:
    weights = np.arange(1, length + 1, dtype=float)
    w_sum = weights.sum()
    return series.rolling(length).apply(lambda x: np.dot(x, weights) / w_sum, raw=True)


def hma(series: pd.Series, length: int) -> pd.Series:
    return wma(2 * wma(series, length // 2) - wma(series, length), int(np.sqrt(length)))


def calculate_next_size(cum_profit: float, prev_nano_eq: int) -> int:
    target = 2 + int(max(0.0, cum_profit) // 500)
    return max(2, min(target, prev_nano_eq + 1))


def format_size(nano_eq: int) -> tuple[str, float, float]:
    if nano_eq >= 10:
        return "1 Micro (MES)", 5.0, 0.5 * 10
    return f"{nano_eq} Nano", nano_eq * 0.5, 0.5 * nano_eq


def main() -> None:
    df = load_prices()
    close = df["Close"]

    sma200 = close.rolling(200).mean()
    hma100 = hma(close, 100)
    dpo50 = close - close.rolling(50).mean().shift(50 // 2 + 1)

    last_date = df.index[-1].strftime("%Y-%m-%d")
    c_now, c_prev = float(close.iloc[-1]), float(close.iloc[-2])
    sma_now, sma_prev = float(sma200.iloc[-1]), float(sma200.iloc[-2])
    hma_now = float(hma100.iloc[-1])
    dpo_now = float(dpo50.iloc[-1])

    state = load_state()
    if state.get("last_processed_date") == last_date:
        print(f"Sesión {last_date} ya procesada.")
        return

    entry_signal = (c_now > hma_now) and (c_now > sma_now) and (dpo_now > -100)
    exit_sma2 = (c_now < sma_now) and (c_prev < sma_prev)
    exit_dpo1 = dpo_now < -100
    exit_signal = exit_sma2 or exit_dpo1

    msg = None

    if not state["in_position"] and entry_signal:
        nano_eq = calculate_next_size(state["cumulative_profit"], state["prev_nano_eq"])
        label, _, _ = format_size(nano_eq)
        state["in_position"] = True
        state["entry_price"] = c_now
        state["entry_date"] = last_date
        state["current_nano_eq"] = nano_eq
        msg = (
            f"🟢 <b>ENTRADA LARGO SP500 (1D)</b>\n"
            f"Fecha: {last_date}\n"
            f"Precio: <b>{c_now:.2f}</b>\n"
            f"Tamaño: <b>{label}</b>\n"
            f"Acumulado neto: ${state['cumulative_profit']:.2f}"
        )

    elif state["in_position"] and exit_signal:
        nano_eq = state["current_nano_eq"]
        label, point_val, comm = format_size(nano_eq)
        raw_pts = c_now - state["entry_price"]
        pnl = (raw_pts - 0.5) * point_val - comm
        state["cumulative_profit"] += pnl
        state["prev_nano_eq"] = nano_eq
        state["in_position"] = False
        reason = "DPO50 < -100" if exit_dpo1 else "SMA200 (2 sesiones)"

        msg = (
            f"🔴 <b>SALIDA LARGO SP500 (1D)</b>\n"
            f"Fecha: {last_date} ({reason})\n"
            f"Entrada: {state['entry_price']:.2f} → Salida: <b>{c_now:.2f}</b>\n"
            f"Tamaño: {label} | Puntos: {raw_pts:+.2f}\n"
            f"PnL neto: <b>${pnl:+.2f}</b>\n"
            f"Acumulado neto: <b>${state['cumulative_profit']:+.2f}</b>"
        )

    state["last_processed_date"] = last_date
    save_state(state)

    if msg:
        send_telegram(msg)
    else:
        print(
            f"[{last_date}] Sin señal | Cierre={c_now:.2f} | "
            f"Pos={state['in_position']} | Acum=${state['cumulative_profit']:.2f}"
        )


if __name__ == "__main__":
    main()
