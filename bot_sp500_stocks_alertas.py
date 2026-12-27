import json
import os
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import requests
import yfinance as yf

STATE_FILE = "estado_posiciones.json"
TICKERS_FILE = "tickers_usa.json"

# Lista base verificada (formato Yahoo Finance: puntos reemplazados por guiones)
TICKERS_SP500_BASE = [
    "AAPL", "ABBV", "ABT", "ADI", "AMAT", "AMD", "AMGN", "AMZN", "ANET", "APH",
    "AVGO", "AXP", "BAC", "BLK", "BRK-B", "C", "CAT", "COP", "COST", "CRWD",
    "CSCO", "CVX", "DELL", "DIS", "GE", "GEV", "GILD", "GOOGL", "GS", "HD",
    "IBM", "INTC", "JNJ", "JPM", "KLAC", "KO", "LIN", "LLY", "LRCX", "MA",
    "MCD", "META", "MRK", "MS", "MSFT", "MU", "NEE", "NFLX", "NVDA", "ORCL",
    "PANW", "PEP", "PG", "PLTR", "PM", "QCOM", "RTX", "T", "TMO", "TSLA",
    "TXN", "UNH", "UNP", "V", "VZ", "WELL", "WFC", "WMT", "XOM",
]


def normalizar_ticker(ticker: str) -> str:
    return str(ticker).strip().upper().replace(".", "-").replace("/", "-")


def obtener_tickers() -> list[str]:
    tickers = {normalizar_ticker(t) for t in TICKERS_SP500_BASE if str(t).strip()}

    if os.path.exists(TICKERS_FILE):
        try:
            with open(TICKERS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list) and data:
                tickers = {normalizar_ticker(t) for t in data if str(t).strip()}
                print(f"Tickers cargados desde {TICKERS_FILE}: {len(tickers)}")
                return sorted(tickers)
        except Exception as exc:
            print(f"Aviso leyendo {TICKERS_FILE} ({exc}). Usando lista base.")

    print(f"Usando lista base incrustada: {len(tickers)} tickers.")
    return sorted(tickers)


def cargar_estado(path: str = STATE_FILE) -> dict[str, bool]:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return {}
        return {normalizar_ticker(k): bool(v) for k, v in raw.items()}
    except Exception as exc:
        print(f"Aviso cargando {path} ({exc}). Iniciando estado vacío.")
        return {}


def guardar_estado(estado: dict[str, bool], path: str = STATE_FILE) -> None:
    ordenado = {k: bool(estado[k]) for k in sorted(estado.keys())}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(ordenado, f, indent=2, ensure_ascii=False)
        f.write("\n")


def wma(series: pd.Series, period: int) -> pd.Series:
    weights = np.arange(1, period + 1, dtype=float)
    denom = weights.sum()

    def _calc(values: np.ndarray) -> float:
        return float(np.dot(values, weights) / denom)

    return series.rolling(period, min_periods=period).apply(_calc, raw=True)


def hma(series: pd.Series, period: int) -> pd.Series:
    half_len = max(1, period // 2)
    sqrt_len = max(1, int(round(np.sqrt(period))))
    wma_half = wma(series, half_len)
    wma_full = wma(series, period)
    diff = 2.0 * wma_half - wma_full
    return wma(diff, sqrt_len)


def extraer_cierres(df_download: pd.DataFrame, ticker: str, total_tickers: int) -> pd.Series | None:
    if df_download is None or df_download.empty:
        return None

    try:
        if total_tickers == 1:
            if "Close" in df_download.columns:
                serie = df_download["Close"]
            else:
                return None
        else:
            if isinstance(df_download.columns, pd.MultiIndex):
                level_0 = df_download.columns.get_level_values(0)
                level_1 = df_download.columns.get_level_values(1)
                if "Close" in level_0 and ticker in level_1:
                    serie = df_download["Close"][ticker]
                elif ticker in level_0 and "Close" in df_download[ticker].columns:
                    serie = df_download[ticker]["Close"]
                else:
                    return None
            else:
                return None

        if isinstance(serie, pd.DataFrame):
            serie = serie.iloc[:, 0]
        serie = pd.to_numeric(serie, errors="coerce").dropna()
        return serie if not serie.empty else None
    except Exception:
        return None


def obtener_credenciales_telegram() -> tuple[str, str]:
    token = (
        os.getenv("TELEGRAM_BOT_TOKEN")
        or os.getenv("TELEGRAM_TOKEN")
        or ""
    ).strip()
    chat_id = (
        os.getenv("TELEGRAM_CHAT_ID")
        or os.getenv("TELEGRAM_CHANNEL_ID")
        or ""
    ).strip()
    return token, chat_id


def enviar_telegram(mensaje: str, max_reintentos: int = 3) -> bool:
    token, chat_id = obtener_credenciales_telegram()

    if not token or not chat_id:
        print("Aviso: TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID no configurados. Mensaje no enviado.")
        print(mensaje)
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    max_len = 3900
    chunks = [mensaje[i : i + max_len] for i in range(0, len(mensaje), max_len)]
    todo_ok = True

    for idx, chunk in enumerate(chunks, start=1):
        payload = {
            "chat_id": chat_id,
            "text": chunk,
            "disable_web_page_preview": True,
        }
        parte_ok = False

        for intento in range(1, max_reintentos + 1):
            try:
                resp = requests.post(url, json=payload, timeout=20)
                if resp.status_code == 200:
                    data = resp.json() if resp.content else {}
                    if data.get("ok", False):
                        print(f"Telegram enviado correctamente (parte {idx}/{len(chunks)}).")
                        parte_ok = True
                        break
                    print(f"Error Telegram API (parte {idx}, intento {intento}): {data}")
                    break
                if resp.status_code == 429 or resp.status_code >= 500:
                    espera = 2 * intento
                    print(
                        f"Aviso Telegram transitorio (parte {idx}, intento {intento}): "
                        f"{resp.status_code}. Reintentando en {espera}s..."
                    )
                    time.sleep(espera)
                    continue
                print(f"Error Telegram (parte {idx}, intento {intento}): {resp.status_code} {resp.text}")
                break
            except Exception as exc:
                if intento < max_reintentos:
                    espera = 2 * intento
                    print(
                        f"Excepción enviando a Telegram (parte {idx}, intento {intento}): "
                        f"{exc}. Reintentando en {espera}s..."
                    )
                    time.sleep(espera)
                else:
                    print(f"Excepción enviando a Telegram (parte {idx}): {exc}")

        if not parte_ok:
            todo_ok = False

    return todo_ok


def evaluar_ticker(cierres: pd.Series, en_posicion: bool) -> tuple[str | None, dict[str, float]]:
    min_bars = 220
    if len(cierres) < min_bars:
        return None, {}

    sma200 = cierres.rolling(200, min_periods=200).mean()
    hma100 = hma(cierres, 100)

    c_last = float(cierres.iloc[-1])
    c_prev = float(cierres.iloc[-2])
    sma_last = float(sma200.iloc[-1])
    sma_prev = float(sma200.iloc[-2])
    hma_last = float(hma100.iloc[-1])

    if any(np.isnan(x) for x in (c_last, c_prev, sma_last, sma_prev, hma_last)):
        return None, {}

    info = {
        "close": c_last,
        "hma100": hma_last,
        "sma200": sma_last,
    }

    if not en_posicion:
        if c_last > hma_last and c_last > sma_last:
            return "ENTRY", info
    else:
        if c_last < sma_last and c_prev < sma_prev:
            return "EXIT", info

    return None, info


def configurar_cache_yfinance() -> None:
    try:
        tz_cache_dir = "/tmp/yf_tz_cache"
        os.makedirs(tz_cache_dir, exist_ok=True)
        yf.set_tz_cache_location(tz_cache_dir)
    except Exception:
        pass


def main() -> None:
    inicio = time.time()
    configurar_cache_yfinance()
    tickers = obtener_tickers()
    estado = cargar_estado(STATE_FILE)

    entradas: list[tuple[str, dict[str, float]]] = []
    salidas: list[tuple[str, dict[str, float]]] = []

    batch_size = 50
    for i in range(0, len(tickers), batch_size):
        lote = tickers[i : i + batch_size]
        try:
            df = yf.download(
                tickers=lote,
                period="2y",
                interval="1d",
                group_by="column",
                auto_adjust=True,
                progress=False,
                threads=False,
            )
        except Exception as exc:
            print(f"Error descargando lote {i // batch_size + 1}: {exc}")
            continue

        for ticker in lote:
            cierres = extraer_cierres(df, ticker, len(lote))
            if cierres is None:
                continue

            en_pos = estado.get(ticker, False)
            senal, info = evaluar_ticker(cierres, en_pos)

            if senal == "ENTRY":
                estado[ticker] = True
                entradas.append((ticker, info))
            elif senal == "EXIT":
                estado[ticker] = False
                salidas.append((ticker, info))

        if i + batch_size < len(tickers):
            time.sleep(1)

    guardar_estado(estado, STATE_FILE)

    ahora = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    duracion = round(time.time() - inicio, 1)
    estado_telegram = "no_aplicable"

    if entradas or salidas:
        lineas = [f"📊 Alertas Stocks 1D ({ahora})", ""]
        if entradas:
            lineas.append("🟢 ENTRADAS (Close > HMA100 & SMA200):")
            for t, d in entradas:
                lineas.append(
                    f"• {t}: C={d['close']:.2f} | HMA100={d['hma100']:.2f} | SMA200={d['sma200']:.2f}"
                )
            lineas.append("")
        if salidas:
            lineas.append("🔴 SALIDAS (2 cierres < SMA200):")
            for t, d in salidas:
                lineas.append(
                    f"• {t}: C={d['close']:.2f} | SMA200={d['sma200']:.2f}"
                )
        enviado = enviar_telegram("\n".join(lineas).strip())
        estado_telegram = "enviado" if enviado else "fallido"
    else:
        print(f"Sin señales nuevas en {len(tickers)} tickers ({duracion}s).")

    print(
        f"Resumen -> Tickers: {len(tickers)} | Entradas: {len(entradas)} | "
        f"Salidas: {len(salidas)} | Telegram: {estado_telegram} | "
        f"Posiciones activas: {sum(1 for v in estado.values() if v)} | Tiempo: {duracion}s"
    )


if __name__ == "__main__":
    main()
