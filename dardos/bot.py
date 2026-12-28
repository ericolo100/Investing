"""Bot de avisos de valor en dardos (pre-partido). Uso: python bot.py [--mercados]"""
import datetime as dt
import json, math, os, sys, time
from functools import lru_cache
import requests
import valoracion
import darts_api

API = "https://darts.sportmicro.com"
KEY = os.environ.get("SPORTMICRO_API_KEY", "")
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")


def api(ruta, **params):
    time.sleep(2)  # la API exige una pausa entre llamadas
    r = requests.get(f"{API}/{ruta}", params={"apiKey": KEY, **params}, timeout=60)
    if r.status_code == 404:  # sin datos en ese periodo
        return []
    if not r.ok:  # sin imprimir la URL, que lleva la clave
        raise RuntimeError(f"API {ruta}: HTTP {r.status_code} {r.text[:150]}")
    return r.json()


def catalogo():
    """Mercados de dardos (sportId 19); se descarga una vez."""
    if not os.path.exists("mercados.json"):
        datos = api("markets", sportId=19)
        with open("mercados.json", "w") as f: json.dump(datos, f)
    with open("mercados.json") as f:
        return {str(m["marketId"]): m for m in json.load(f) if m["sportId"] == 19}


def convertir(datos, cat):
    """Respuesta de Sport Micro -> {casa: [{name, odds}]}"""
    lados = {"1": "home", "2": "away", "over": "over", "under": "under"}
    res = {}
    for casa, libro in (datos or {}).get("bookmakerOdds", {}).items():
        for mid, mercado in (libro.get("markets") or {}).items():
            info = cat.get(mid)
            if not info:
                continue
            nombres = {str(o["outcomeId"]): o["outcomeName"].lower() for o in info["outcomes"]}
            cuotas = {"hdp": info.get("handicap", 0)}
            for oid, salida in mercado["outcomes"].items():
                precio = salida.get("players", {}).get("0", {})
                lado = lados.get(nombres.get(oid, ""))
                if lado and precio.get("price") and precio.get("active") is not False:
                    cuotas[lado] = precio["price"]
            res.setdefault(casa, []).append({"name": info["marketName"], "odds": [cuotas]})
    return res


def telegram(texto):
    r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                      json={"chat_id": TG_CHAT, "text": texto}, timeout=20)
    if not r.ok:
        raise RuntimeError(f"Telegram: HTTP {r.status_code}")


# ---------- Modelo: leg -> set -> partido ----------
def logistica(x):
    return 1 / (1 + math.exp(-x))


@lru_cache(maxsize=4096)
def distribucion(x, sets, legs, hold):
    """{(sets_local, sets_visit, legs_local, legs_visit): prob}.
    x = ventaja del local; hold = prob. de ganar el leg que empiezas, entre iguales."""
    base = math.log(hold / (1 - hold))
    p_saca_local = logistica(base + x)          # local gana si empieza él
    p_saca_visit = 1 - logistica(base - x)      # local gana si empieza el rival

    @lru_cache(None)
    def un_set(a, b, saca):
        if a == legs: return {(1, 0, a, b): 1.0}
        if b == legs: return {(0, 1, a, b): 1.0}
        turno = saca ^ ((a + b) % 2)
        p = p_saca_local if turno == 0 else p_saca_visit
        res = {}
        for prob, sig in ((p, (a + 1, b)), (1 - p, (a, b + 1))):
            for k, v in un_set(*sig, saca).items():
                res[k] = res.get(k, 0) + prob * v
        return res

    @lru_cache(None)
    def partido(sa, sb, saca):
        if sa == sets or sb == sets: return {(sa, sb, 0, 0): 1.0}
        res = {}
        for (ga, gb, la, lb), p in un_set(0, 0, saca).items():
            for (fa, fb, ra, rb), q in partido(sa + ga, sb + gb, saca ^ 1).items():
                k = (fa, fb, la + ra, lb + rb)
                res[k] = res.get(k, 0) + p * q
        return res

    total = {}
    for saca in (0, 1):  # no sabemos quién gana la diana: media
        for k, v in partido(0, 0, saca).items():
            total[k] = total.get(k, 0) + v / 2
    return total


def prob_ganar(dist):
    return sum(p for (a, b, _, _), p in dist.items() if a > b)


def calibrar(p_match, sets, legs, hold):
    """Busca la ventaja x que reproduce la probabilidad de ganar el partido."""
    lo, hi = -4.0, 4.0
    for _ in range(30):
        m = (lo + hi) / 2
        if prob_ganar(distribucion(round(m, 5), sets, legs, hold)) < p_match: lo = m
        else: hi = m
    return round((lo + hi) / 2, 5)


def prob_modelo(dist, tipo, lado, linea):
    """(prob. ganar, prob. nula) de una selección."""
    gana = nula = 0.0
    for (sa, sb, la, lb), p in dist.items():
        if tipo == "ml":
            margen = sa - sb
        elif tipo.startswith("hcp"):
            margen = (sa - sb if tipo == "hcp_sets" else la - lb) + linea
        else:
            margen = (sa + sb if tipo == "total_sets" else la + lb) - linea
        if lado in ("away", "under"):
            margen = -margen
        if margen > 0: gana += p
        elif margen == 0: nula += p
    return gana, nula


# ---------- Cuotas ----------
def lineas(mercados, nombres):
    """{(tipo, linea): {lado: cuota}} solo para los mercados configurados."""
    res = {}
    for m in mercados:
        tipo = nombres.get(m.get("name"))
        if not tipo: continue
        lados = ("over", "under") if tipo.startswith("total") else ("home", "away")
        for o in m.get("odds", []):
            try:
                cuotas = {l: float(o[l]) for l in lados}
                linea = 0.0 if tipo == "ml" else float(o["hdp"])
            except (KeyError, TypeError, ValueError):
                continue
            if all(c > 1 for c in cuotas.values()):
                res[(tipo, linea)] = cuotas
    return res


def sin_margen(cuotas):
    inv = {l: 1 / c for l, c in cuotas.items()}
    s = sum(inv.values())
    return {l: v / s for l, v in inv.items()}


def analizar(ev, datos, cfg):
    nombre = f'{ev["home"]} vs {ev["away"]}'
    partido = cfg["partidos"].get(nombre)
    if not partido:
        print(f"Sin formato en partidos.json: {nombre}")
        return []
    casas = datos.get("bookmakers", {})
    apuesta = lineas(casas.get(cfg["casa"], []), cfg["mercados"])
    ref = lineas(casas.get(cfg["referencia"], []), cfg["mercados"])
    sets, legs, hold = partido["sets"], partido["legs"], cfg["hold"]
    p_local = partido.get("prob_local")  # tu propia estimación (opcional)
    p_mercado = p_local
    if p_mercado is None and ("ml", 0.0) in ref:
        p_mercado = sin_margen(ref[("ml", 0.0)])["home"]
    if p_mercado is None:
        return []
    estimaciones = [valoracion.probabilidad(cfg["elo"], ev["home"], ev["away"])]
    if os.environ.get("DARTS_API_KEY") and cfg.get("con_estadisticas", True):
        try:
            a = darts_api.estadisticas(ev["home"])
            b = darts_api.estadisticas(ev["away"]) if a else None
            x = valoracion.ventaja_estadistica(a, b) if a and b else None
            if x is not None:
                estimaciones.append(prob_ganar(distribucion(round(x, 5), sets, legs, hold)))
        except darts_api.SinPlan as e:
            print(f"DARTS API: {e}; sigo solo con Elo")
            cfg["con_estadisticas"] = False
        except Exception as e:
            print("DARTS API:", e if isinstance(e, RuntimeError) else type(e).__name__)
    estimaciones = [p for p in estimaciones if p is not None]
    p_stats = sum(estimaciones) / len(estimaciones) if estimaciones else None
    if p_stats is None:
        print(f"Sin datos suficientes de jugadores: {nombre}")
        if cfg["exigir_datos"]:
            return []
        p_local = p_mercado
    else:
        w = cfg["peso_jugadores"]
        p_local = (1 - w) * p_mercado + w * p_stats
    dist = distribucion(calibrar(p_local, sets, legs, hold), sets, legs, hold)
    avisos = []
    for (tipo, linea), cuotas in apuesta.items():
        for lado, cuota in cuotas.items():
            entera = tipo != "ml" and linea == int(linea)
            if (tipo, linea) in ref and "prob_local" not in partido and p_stats is None and not entera:
                p, nula, fuente = sin_margen(ref[(tipo, linea)])[lado], 0.0, cfg["referencia"]
            else:
                p, nula = prob_modelo(dist, tipo, lado, linea)
                fuente = "modelo"
            ev_esp = p * cuota + nula - 1
            if not cfg["ev_min"] <= ev_esp <= cfg["ev_max"]:
                continue
            superior = None
            if p_stats is not None and lado in ("home", "away"):
                superior = p_stats if lado == "home" else 1 - p_stats
            if cfg["exigir_superioridad"] and superior is not None and superior < 0.60:
                continue
            kelly = ev_esp / ((cuota - 1))
            stake = min(kelly * cfg["fraccion_kelly"], cfg["stake_max"])
            l = -linea if lado == "away" and tipo.startswith("hcp") else linea
            quien = {"home": ev["home"], "away": ev["away"],
                     "over": "Más de", "under": "Menos de"}[lado]
            detalle = "" if tipo == "ml" else f" {l:+g}" if tipo.startswith("hcp") else f" {l:g}"
            clave = f'{ev["id"]}|{tipo}|{linea}|{lado}'
            analisis = ""
            if p_stats is not None:
                fav = ev["home"] if p_stats >= 0.5 else ev["away"]
                analisis = (f"\nJugadores: {valoracion.nivel(p_stats)} "
                            f"({fav} {max(p_stats, 1 - p_stats):.0%} según estadísticas; "
                            f"{ev['home']} {p_mercado:.0%} según mercado)")
            avisos.append((clave, cuota,
                f"🎯 {nombre}\n{ev.get('date', '')} (UTC)\n{tipo}: {quien}{detalle}\n"
                f"Cuota {cfg['casa']}: {cuota:.2f} | justa: {(1 - nula) / p:.2f}\n"
                f"Valor estimado: {ev_esp:+.1%} ({fuente})\nStake orientativo: {stake:.1%} del bank{analisis}"))
    return avisos


def main():
    """Una pasada y termina: prográmalo una vez al día. --prueba / --partidos / --mercados para configurar."""
    if "--prueba" in sys.argv:
        telegram("✅ El bot de dardos está conectado a Telegram")
        print("Mensaje de prueba enviado")
        return
    if not KEY:
        sys.exit("Falta el secreto ODDSPAPI_KEY")
    with open("partidos.json", encoding="utf-8") as f: cfg = json.load(f)
    enviados = {}
    if os.path.exists("enviados.json"):
        with open("enviados.json") as f: enviados = json.load(f)
    if os.environ.get("DARTS_API_KEY"):
        try:
            darts_api.guardar_resultados_de_ayer()
        except Exception as e:
            print("DARTS API:", e if isinstance(e, RuntimeError) else type(e).__name__)
    cfg["elo"] = valoracion.cargar()
    cat = catalogo()
    ahora = dt.datetime.now(dt.timezone.utc)
    iso = "%Y-%m-%dT%H:%M:%SZ"
    lista = api("fixtures", sportId=19, statusId=0, hasOdds="true",
                **{"from": ahora.strftime(iso), "to": (ahora + dt.timedelta(days=3)).strftime(iso)})
    eventos = [{"id": f["fixtureId"], "home": f["participant1Name"],
                "away": f["participant2Name"], "date": f["startTime"]}
               for f in sorted(lista, key=lambda f: f["startTime"])]
    if "--partidos" in sys.argv:
        for e in eventos: print(f'{e["date"]}  {e["home"]} vs {e["away"]}')
        return
    ver = "--mercados" in sys.argv
    if not ver:  # no gastamos llamadas en partidos sin formato anotado
        eventos = [e for e in eventos if f'{e["home"]} vs {e["away"]}' in cfg["partidos"]]
    for ev in eventos[:1 if ver else cfg["max_eventos"]]:
        try:
            datos = api("odds", fixtureId=ev["id"],
                        bookmakers=f'{cfg["casa"]},{cfg["referencia"]}')
            casas = convertir(datos, cat)
            if ver:
                print(f'{ev["home"]} vs {ev["away"]}')
                for casa, ms in casas.items():
                    for m in ms: print(" ", casa, m["name"], m["odds"][0])
                return
            for clave, cuota, texto in analizar(ev, {"bookmakers": casas}, cfg):
                if clave in enviados and cuota < enviados[clave] * 1.05:
                    continue
                if os.environ.get("DARTS_API_KEY"):
                    texto += darts_api.resumen(ev["home"], ev["away"])
                telegram(texto)
                enviados[clave] = cuota
                with open("enviados.json", "w") as f: json.dump(enviados, f)
        except Exception as e:
            print("Error en evento:", type(e).__name__, e if isinstance(e, RuntimeError) else "")


if __name__ == "__main__":
    main()
