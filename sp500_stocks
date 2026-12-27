import json
import os
import time
import requests
import numpy as np
import pandas as pd
import yfinance as yf

# ================= CONFIGURACIÓN =================
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "TU_TOKEN_DE_BOTFATHER")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "TU_CHAT_ID")

INDICES_EXTRA = ["^GSPC", "^IXIC", "^NDX", "^DJI", "SPY", "QQQ"]
STATE_FILE = "estado_posiciones.json"
TICKERS_CACHE_FILE = "tickers_cache.json"
BATCH_SIZE = 50
MAX_TELEGRAM_CHARS = 3900
# =================================================


def enviar_telegram(mensaje: str):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    # Dividir mensajes largos para respetar el límite de Telegram (~4096 caracteres)
    partes = [
        mensaje[i : i + MAX_TELEGRAM_CHARS]
        for i in range(0, len(mensaje), MAX_TELEGRAM_CHARS)
    ]
    for parte in partes:
        payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": parte,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            r = requests.post(url, json=payload, timeout=15)
            r.raise_for_status()
            time.sleep(0.3)
        except Exception as e:
            print(f"Error enviando mensaje a Telegram: {e}")


def _fetch_html(url: str) -> str:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )
    }
    resp = requests.get(url, headers=headers, timeout=20)
    resp.raise_for_status()
    return resp.text


def obtener_sp500_tickers() -> list[str]:
    html = _fetch_html("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies")
    tables = pd.read_html(html)
    df = tables[0]
    col = "Symbol" if "Symbol" in df.columns else df.columns[0]
    return [str(t).strip().replace(".", "-") for t in df[col].dropna().tolist()]


def obtener_nasdaq100_tickers() -> list[str]:
    html = _fetch_html("https://en.wikipedia.org/wiki/Nasdaq-100")
    tables = pd.read_html(html)
    for df in tables:
        cols = [str(c) for c in df.columns]
        for candidate in ("Ticker", "Symbol"):
            if candidate in cols:
                return [
                    str(t).strip().replace(".", "-")
                    for t in df[candidate].dropna().tolist()
                ]
    raise ValueError("No se encontró la tabla de constituyentes del Nasdaq 100.")


def cargar_universo_tickers() -> list[str]:
    tickers = set()
    try:
        sp500 = obtener_sp500_tickers()
        nasdaq100 = obtener_nasdaq100_tickers()
        tickers.update(sp500)
        tickers.update(nasdaq100)
        with open(TICKERS_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(tickers), f, indent=2)
        print(f"Universo cargado online: {len(tickers)} acciones únicas.")
    except Exception as e:
        print(f"Aviso: no se pudo actualizar el listado online ({e}).")
        if os.path.exists(TICKERS_CACHE_FILE):
            with open(TICKERS_CACHE_FILE, "r", encoding="utf-8") as f:
                tickers.update(json.load(f))
            print(f"Usando caché local: {len(tickers)} acciones.")
        else:
            raise RuntimeError("Sin listado online ni caché local de tickers.")

    # Mantener índices/ETFs de referencia fuera o dentro según prefieras
    return sorted(tickers)


def wma(series: pd.Series, period: int) -> pd.Series:
    weights = np.arange(1, period + 1)
    return series.rolling(period).apply(
        lambda x: np.dot(x, weights) / weights.sum(), raw=True
    )


def hma(series: pd.Series, period: int = 100) -> pd.Series:
    half_length = int(period / 2)
    sqrt_length = int(np.sqrt(period))
    raw_hma = 2 * wma(series, half_length) - wma(series, period)
    return wma(raw_hma, sqrt_length)


def cargar_estado() -> dict:
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def guardar_estado(estado: dict):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(estado, f, indent=2, sort_keys=True)


def chunks(lst: list[str], size: int):
    for i in range(0, len(lst), size):
        yield lst[i : i + size]


def extraer_df_ticker(data: pd.DataFrame, ticker: str) -> pd.DataFrame:
    if data.empty:
        return pd.DataFrame()
    if isinstance(data.columns, pd.MultiIndex):
        lvl0 = data.columns.get_level_values(0)
        lvl1 = data.columns.get_level_values(1)
        if ticker in lvl0:
            return data[ticker].dropna(how="all")
        if ticker in lvl1:
            return data.xs(ticker, axis=1, level=1).dropna(how="all")
        return pd.DataFrame()
    return data.dropna(how="all")


def analizar_mercado():
    estado = cargar_estado()
    acciones = cargar_universo_tickers()
    todos_tickers = acciones + [t for t in INDICES_EXTRA if t not in acciones]

    alertas_compra = []
    alertas_venta = []
    procesados = 0

    for lote in chunks(todos_tickers, BATCH_SIZE):
        try:
            data = yf.download(
                tickers=lote,
                period="2y",
                interval="1d",
                group_by="ticker",
                auto_adjust=True,
                threads=True,
                progress=False,
            )
        except Exception as e:
            print(f"Error descargando lote {lote[:3]}...: {e}")
            continue

        for ticker in lote:
            try:
                df = extraer_df_ticker(data, ticker)
                if df.empty or "Close" not in df.columns:
                    continue

                close = df["Close"].dropna()
                if len(close) < 220:
                    continue

                sma200 = close.rolling(window=200).mean()
                hma100 = hma(close, 100)

                fecha = close.index[-1].strftime("%Y-%m-%d")
                close_hoy = float(close.iloc[-1])
                close_ayer = float(close.iloc[-2])
                sma200_hoy = float(sma200.iloc[-1])
                sma200_ayer = float(sma200.iloc[-2])
                hma100_hoy = float(hma100.iloc[-1])

                if any(
                    np.isnan(v)
                    for v in (
                        close_hoy,
                        close_ayer,
                        sma200_hoy,
                        sma200_ayer,
                        hma100_hoy,
                    )
                ):
                    continue

                en_posicion = bool(estado.get(ticker, False))

                # Compra: sin posición y cierre > HMA 100 y > SMA 200
                if not en_posicion and close_hoy > hma100_hoy and close_hoy > sma200_hoy:
                    estado[ticker] = True
                    alertas_compra.append(
                        f"<b>{ticker}</b> ({fecha}): <code>{close_hoy:.2f}</code> "
                        f"| HMA100 {hma100_hoy:.2f} | SMA200 {sma200_hoy:.2f}"
                    )

                # Venta: en posición y 2 cierres consecutivos < SMA 200
                elif en_posicion and close_ayer < sma200_ayer and close_hoy < sma200_hoy:
                    estado[ticker] = False
                    alertas_venta.append(
                        f"<b>{ticker}</b> ({fecha}): <code>{close_hoy:.2f}</code> "
                        f"| Ayer {close_ayer:.2f} &lt; SMA200 {sma200_hoy:.2f}"
                    )

                procesados += 1
            except Exception as e:
                print(f"[{ticker}] Error: {e}")

        time.sleep(1.0)

    guardar_estado(estado)
    print(
        f"Revisados: {procesados} | Compras: {len(alertas_compra)} | Ventas: {len(alertas_venta)}"
    )

    if alertas_compra or alertas_venta:
        cabecera = (
            f"📊 <b>ALERTAS 1D (S&amp;P 500 + NASDAQ 100)</b>\n"
            f"Activos evaluados: {procesados}\n\n"
        )
        cuerpo = ""
        if alertas_compra:
            cuerpo += (
                f"🟢 <b>COMPRAS ({len(alertas_compra)})</b> — <i>Ejecutar próxima apertura</i>:\n"
                + "\n".join(alertas_compra)
                + "\n\n"
            )
        if alertas_venta:
            cuerpo += (
                f"🔴 <b>VENTAS ({len(alertas_venta)})</b> — <i>Cerrar próxima apertura</i>:\n"
                + "\n".join(alertas_venta)
            )
        enviar_telegram(cabecera + cuerpo)
    else:
        print("Sin señales nuevas hoy.")


if __name__ == "__main__":
    analizar_mercado()
