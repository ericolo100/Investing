"""Bot de avisos de valor en dardos (pre-partido). Cuotas: PulseScore. Jugadores: Darts API.

Uso: python bot.py [--prueba | --partidos | --mercados]
"""
import datetime as dt
import json, math, os, sys, time
from functools import lru_cache
import requests

# darts_api.py lee DARTS_API_KEY: se admite también el nombre del secreto
if not os.environ.get("DARTS_API_KEY") and os.environ.get("DARTS_API"):
    os.environ["DARTS_API_KEY"] = os.environ["DARTS_API"]

import valoracion
import darts_api

ODDS_API = "https://api.pulsescore.net/api"
ODDS_KEY = os.environ.get("PULSESCORE_API_KEY", "")
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")


# ---------- PulseScore ----------
def eventos_de(casa):
    """Partidos de dardos (sin empezar) de una casa, con sus mercados."""
    base = f"{ODDS_API}/v3/bet365" if casa == "bet365" else f"{ODDS_API}/{casa}"
    res, pagina = [], 1
    while pagina <= 5:  # tope para no gastar el cupo mensual
        time.sleep(1.1)  # plan gratis: 1 petición por segundo
        r = requests.get(f"{base}/darts/events", params={"page": pagina, "limit": 30},
                         headers={"X-Secret": ODDS_KEY}, timeout=60)
        if not r.ok:
            raise RuntimeError(f"PulseScore {casa}: HTTP {r.status_code} {r.text[:200]}")
        datos = r.json()
        res += datos.get("events", [])
        if not datos.get("hasNextPage"):
            break
        pagina += 1
    return res


def mercados(evento, claves):
    """Selecciones activas de los mercados de partido completo con esas claves."""
    for m in evento.get("markets", []):
        if (m.get("canonicalMarket") in claves and m.get("period") == "FULL_TIME"
                and m.get("isActive", True)):
            yield {x.get("canonicalOutcome"): x for x in m.get("selections", [])
                   if x.get("isActive", True) and (x.get("odds") or 0) > 1}


def cuotas_ganador(evento):
    """{"home": cuota, "away": cuota} del mercado de ganador, o {}."""
    for c in mercados(evento, ("MATCH_RESULT", "DRAW_NO_BET")):
        if set(c) == {"HOME", "AWAY"}:
            return {"home": c["HOME"]["odds"], "away": c["AWAY"]["odds"]}
    return {}


def cuotas_lineas(evento):
    """Hándicap y total de sets: {(tipo, linea): {lado: cuota}}."""
    res = {}
    for c in mercados(evento, ("SET_HANDICAP",)):
        if set(c) == {"HOME", "AWAY"} and c["HOME"].get("line") is not None:
            res[("hcp_sets", float(c["HOME"]["line"]))] = {
                "home": c["HOME"]["odds"], "away": c["AWAY"]["odds"]}
    for c in mercados(evento, ("TOTAL_SETS",)):
        if set(c) == {"OVER", "UNDER"} and c["OVER"].get("line") is not None:
            res[("total_sets", float(c["OVER"]["line"]))] = {
                "over": c["OVER"]["odds"], "under": c["UNDER"]["odds"]}
    return res


def clave_partido(local, visit):
    """Mismo partido en las dos casas, aunque cambie el orden de los jugadores."""
    return frozenset((valoracion.normalizar(local), valoracion.normalizar(visit)))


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
def sin_margen(cuotas):
    inv = {l: 1 / c for l, c in cuotas.items()}
    s = sum(inv.values())
    return {l: v / s for l, v in inv.items()}


def extras(partido, al_reves):
    """Hándicaps y totales anotados a mano en partidos.json (opcional)."""
    res = {}
    for linea, local, visit in partido.get("handicap_sets", []):
        if al_reves:
            linea, local, visit = -linea, visit, local
        res[("hcp_sets", float(linea))] = {"home": local, "away": visit}
    for linea, mas, menos in partido.get("total_sets", []):
        res[("total_sets", float(linea))] = {"over": mas, "under": menos}
    return {k: {l: c for l, c in v.items() if c and c > 1} for k, v in res.items()}


def buscar_formato(local, visit, cfg):
    """(datos de partidos.json, orden invertido) para este partido."""
    for nombre, datos in cfg.get("partidos", {}).items():
        a, b = nombre.split(" vs ")
        if clave_partido(a, b) == clave_partido(local, visit):
            return datos, valoracion.normalizar(a) != valoracion.normalizar(local)
    return {}, False


def analizar(ev, ml, ref, cfg, automaticas):
    """ml = cuotas de tu casa; ref = cuotas de la casa de referencia (puede ser {})."""
    nombre = f'{ev["home"]} vs {ev["away"]}'
    partido, al_reves = buscar_formato(ev["home"], ev["away"], cfg)
    apuesta = {("ml", 0.0): ml}
    # hándicaps y totales solo si se ha indicado el formato del partido
    partido = {**cfg.get("formato_por_defecto", {}), **partido}
    if "sets" in partido and "legs" in partido:
        apuesta.update(automaticas)
        apuesta.update(extras(partido, al_reves))
    # para el ganador el formato no influye: se usa uno cualquiera
    sets, legs, hold = partido.get("sets", 1), partido.get("legs", 6), cfg["hold"]
    p_mercado = sin_margen(ref or ml)["home"]
    propia = partido.get("prob_local")
    if propia is not None and al_reves:
        propia = 1 - propia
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
    if propia is not None:  # tu propia estimación manda
        p_local = propia
    elif p_stats is not None:
        w = cfg["peso_jugadores"]
        p_local = (1 - w) * p_mercado + w * p_stats
    elif ref:  # sin datos de jugadores: se compara con la casa de referencia
        p_local = p_mercado
    else:
        print(f"Sin referencia ni datos de jugadores: {nombre}")
        return []
    dist = distribucion(calibrar(p_local, sets, legs, hold), sets, legs, hold)
    avisos = []
    for (tipo, linea), cuotas in apuesta.items():
        for lado, cuota in cuotas.items():
            p, nula = prob_modelo(dist, tipo, lado, linea)
            ev_esp = p * cuota + nula - 1
            if not cfg["ev_min"] <= ev_esp <= cfg["ev_max"]:
                continue
            superior = None
            if p_stats is not None and lado in ("home", "away"):
                superior = p_stats if lado == "home" else 1 - p_stats
            if tipo == "ml" and cfg["exigir_superioridad"] and superior is not None and superior < 0.60:
                continue
            kelly = ev_esp / (cuota - 1)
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
                f"🎯 {nombre}\n{ev.get('date', '')}\n{tipo}: {quien}{detalle}\n"
                f"Cuota: {cuota:.2f} | justa: {(1 - nula) / p:.2f}\n"
                f"Valor estimado: {ev_esp:+.1%} ({'modelo' if p_stats is not None or propia is not None else 'vs referencia'})\nStake orientativo: {stake:.1%} del bank{analisis}"))
    return avisos


def main():
    """Una pasada y termina."""
    if "--prueba" in sys.argv:
        telegram("✅ El bot de dardos está conectado a Telegram")
        print("Mensaje de prueba enviado")
        return
    if not ODDS_KEY:
        sys.exit("Falta el secreto PULSESCORE_API_KEY")
    with open("partidos.json", encoding="utf-8") as f: cfg = json.load(f)
    casa = cfg.get("casa") if isinstance(cfg.get("casa"), str) else "bwin"
    referencia = cfg.get("referencia") if isinstance(cfg.get("referencia"), str) else ""
    eventos = eventos_de(casa)
    print(f"{casa}: {len(eventos)} partidos de dardos")
    if "--partidos" in sys.argv:
        for e in eventos:
            print(f'{e.get("home")} vs {e.get("away")}', cuotas_ganador(e) or "(sin ganador)")
        return
    if "--mercados" in sys.argv:  # nombres de mercado, para revisar los hándicaps
        for e in eventos[:3]:
            print(f'\n{e.get("home")} vs {e.get("away")}')
            for m in e.get("markets", []):
                print(" ", m.get("canonicalMarket"), "|", m.get("period"), "|", m.get("rawName"),
                      [(x.get("canonicalOutcome"), x.get("line"), x.get("odds"))
                       for x in m.get("selections", [])][:4])
        return

    otras = {}
    if referencia:
        try:
            for e in eventos_de(referencia):
                otras[clave_partido(e["home"], e["away"])] = e
        except Exception as e:
            print("Referencia:", e if isinstance(e, RuntimeError) else type(e).__name__)
    enviados = {}
    if os.path.exists("enviados.json"):
        with open("enviados.json") as f: enviados = json.load(f)
    if os.environ.get("DARTS_API_KEY"):
        try:
            darts_api.guardar_resultados_de_ayer()
        except Exception as e:
            print("DARTS API:", e if isinstance(e, RuntimeError) else type(e).__name__)
    cfg["elo"] = valoracion.cargar()

    for bruto in eventos:
        ml = cuotas_ganador(bruto)
        if not ml:
            continue
        nombre = f'{bruto.get("home")} vs {bruto.get("away")}'
        try:
            ev = {"home": bruto["home"], "away": bruto["away"],
                  "id": bruto.get("eventId") or nombre,
                  "date": bruto.get("startTime") or ""}
            otro = otras.get(clave_partido(ev["home"], ev["away"]))
            ref = cuotas_ganador(otro) if otro else {}
            if ref and valoracion.normalizar(otro["home"]) != valoracion.normalizar(ev["home"]):
                ref = {"home": ref["away"], "away": ref["home"]}
            for clave, cuota, texto in analizar(ev, ml, ref, cfg, cuotas_lineas(bruto)):
                if clave in enviados and cuota < enviados[clave] * 1.05:
                    continue
                if os.environ.get("DARTS_API_KEY"):
                    texto += darts_api.resumen(ev["home"], ev["away"])
                telegram(texto)
                enviados[clave] = cuota
                with open("enviados.json", "w") as f: json.dump(enviados, f)
        except Exception as e:
            print("Error en", nombre, type(e).__name__, e if isinstance(e, RuntimeError) else "")


if __name__ == "__main__":
    main()
