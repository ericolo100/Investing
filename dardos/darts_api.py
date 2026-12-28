"""DARTS API: resultados de ayer (clave gratuita) y estadísticas (plan de pago)."""
import csv, datetime as dt, os
import requests
from valoracion import normalizar

API = "https://api.dartsapi.com"
CSV = "resultados.csv"
CAMPOS = ["fecha", "local", "visitante", "gana_local", "match_id"]


class SinPlan(RuntimeError):
    pass


def _get(ruta, **params):
    r = requests.get(API + ruta, params=params, timeout=30,
                     headers={"Authorization": f'Bearer {os.environ["DARTS_API_KEY"]}'})
    if r.status_code == 402:
        raise SinPlan(f"tu plan no incluye {ruta}")
    if not r.ok:
        raise RuntimeError(f"DARTS API {ruta}: HTTP {r.status_code} {r.text[:150]}")
    return r.json()


def guardar_resultados_de_ayer():
    """Añade a resultados.csv los partidos de ayer, sin duplicar."""
    filas = []
    if os.path.exists(CSV):
        with open(CSV, encoding="utf-8") as f: filas = list(csv.DictReader(f))
    vistos = {f.get("match_id") for f in filas}
    cursor, nuevos = None, 0
    for _ in range(10):  # tope de páginas para cuidar el cupo de 50 al día
        params = {"limit": 200, **({"cursor": cursor} if cursor else {})}
        r = _get("/v1/results/yesterday", **params)
        for m in r["data"]:
            if m["match_id"] in vistos:
                continue
            filas.append({"fecha": m["played_on"], "local": m["winner"]["name"],
                          "visitante": m["loser"]["name"], "gana_local": 1,
                          "match_id": m["match_id"]})
            nuevos += 1
        cursor = r["meta"].get("next_cursor")
        if not cursor:
            break
    with open(CSV, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, CAMPOS, extrasaction="ignore")
        w.writeheader(); w.writerows(filas)
    print(f"DARTS API: {nuevos} resultados nuevos")


def estadisticas(nombre):
    """Medias y dobles del jugador, o None. Lanza SinPlan con la clave gratuita."""
    buscado = normalizar(nombre)
    ids = [p["player_id"] for p in _get("/v1/players", q=buscado, limit=20)["data"]
           if normalizar(p["name"]) == buscado]
    if len(ids) != 1:  # ante la duda no adivinamos
        return None
    pid = ids[0]
    desde = (dt.date.today() - dt.timedelta(days=365)).isoformat()
    est = _get(f"/v1/players/{pid}/scoring", **{"from": desde})["data"]["statistics"]
    largo = _get(f"/v1/players/{pid}/form", matches=100)["data"]
    reciente = _get(f"/v1/players/{pid}/form", matches=10)["data"]["three_dart_avg"]
    media = est["scoring"]["three_dart_avg"]["value"]
    dobles = est["finishing"]["checkout_pct"]["value"]
    if None in (media, dobles, reciente):
        return None
    return {"media_12m": float(media), "media_reciente": float(reciente),
            "checkout": float(dobles), "partidos": float(largo["won"] + largo["lost"])}


_cache = {}


def ficha(nombre):
    """Con clave gratuita: trayectoria y puesto en el Order of Merit, o None."""
    buscado = normalizar(nombre)
    if buscado not in _cache:
        if "_oom" not in _cache:
            tabla = _get("/v1/order-of-merit")["data"].get("table") or []
            _cache["_oom"] = {f["player_id"]: f["position"] for f in tabla}
        ids = [p["player_id"] for p in _get("/v1/players", q=buscado, limit=20)["data"]
               if normalizar(p["name"]) == buscado]
        _cache[buscado] = None
        if len(ids) == 1:
            rec = _get(f"/v1/players/{ids[0]}")["data"].get("record") or {}
            if rec.get("win_pct") is not None:
                puesto = _cache["_oom"].get(ids[0])
                _cache[buscado] = (f'{nombre}: {rec["win_pct"]:.0f}% victorias en {rec["matches"]} partidos'
                                   + (f", nº {puesto} del mundo" if puesto else ""))
    return _cache[buscado]


def resumen(local, visitante):
    """Texto informativo para el aviso; no cambia la probabilidad."""
    try:
        lineas = [t for t in (ficha(local), ficha(visitante)) if t]
    except Exception as e:
        print("DARTS API:", e if isinstance(e, RuntimeError) else type(e).__name__)
        return ""
    return "\n" + "\n".join(lineas) if lineas else ""
