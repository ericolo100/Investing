"""Bot de avisos de valor en dardos (pre-partido). Cuotas: SportMicro. Estadísticas: Darts API.

Uso: python bot.py [--prueba | --partidos | --mercados | --crudo ID_PARTIDO]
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

API = "https://darts.sportmicro.com"
KEY = os.environ.get("SPORTMICRO_API_KEY") or os.environ.get("SPORTS_MICRO_API", "")
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")


# ---------- SportMicro ----------
def api(ruta, params):
    """GET a SportMicro. params: lista de pares, para poder repetir un filtro."""
    time.sleep(1)
    r = requests.get(f"{API}/{ruta}", params=params,
                     headers={"Authorization": f"Bearer {KEY}"}, timeout=60)
    if r.status_code == 404:  # sin datos
        return []
    if not r.ok:
        raise RuntimeError(f"SportMicro {ruta}: HTTP {r.status_code} {r.text[:150]}")
    return r.json()


def proximos_partidos(dias=3):
    """[{id, home, away, date}] de los próximos días, ordenados por hora."""
    ahora = dt.datetime.now(dt.timezone.utc)
    iso = "%Y-%m-%dT%H:%M:%SZ"
    filas, offset = [], 0
    while True:
        pagina = api("matches", [
            ("start_time", f"gte.{ahora.strftime(iso)}"),
            ("start_time", f"lt.{(ahora + dt.timedelta(days=dias)).strftime(iso)}"),
            ("order", "start_time.asc"), ("offset", offset), ("limit", 50)])
        filas += pagina
        if len(pagina) < 50:
            break
        offset += 50
    res = []
    for m in filas:
        local, visit = m.get("home_team_name"), m.get("away_team_name")
        if not local or not visit:  # nombres de campo sin confirmar
            raise RuntimeError(f"Campos inesperados en matches: {sorted(m)}")
        res.append({"id": m["id"], "home": local, "away": visit, "date": m["start_time"]})
    return res


def cuotas_ganador(match_id):
    """{bookmaker_id: [{name: "Ganador", odds: [{hdp, home, away}]}]}"""
    filas = api("odds/full-time-results",
                [("match_id", f"eq.{match_id}"), ("is_live", "eq.false")])
    periodos = [p for f in filas for p in (f.get("periods") or [])]
    elegido = os.environ.get("SPORTMICRO_PERIODO")
    if elegido:
        periodos = [p for p in periodos if p.get("period_type") == elegido]
    elif len(periodos) > 1:
        tipos = [p.get("period_type") for p in periodos]
        raise RuntimeError(f"Varios periodos {tipos}: define SPORTMICRO_PERIODO")
    res = {}
    for p in periodos:
        for o in p.get("odds") or []:
            if o.get("home") and o.get("away"):
                res[str(o["bookmaker_id"])] = [{"name": "Ganador", "odds": [
                    {"hdp": 0, "home": o["home"], "away": o["away"]}]}]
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
    nombres = {**cfg.get("mercados", {}), "Ganador": "ml"}
    apuesta = lineas(casas.get(str(cfg["casa"]), []), nombres)
    ref = lineas(casas.get(str(cfg["referencia"]), []), nombres)
    if not apuesta:
        print(f'{nombre}: sin cuotas de la casa {cfg["casa"]} (disponibles: {sorted(casas)})')
        return []
    sets, legs, hold = partido["sets"], partido["legs"], cfg["hold"]
    p_local = partido.get("prob_local")  # tu propia estimación (opcional)
    p_mercado = p_local
    if p_mercado is None and ("ml", 0.0) in ref:
        p_mercado = sin_margen(ref[("ml", 0.0)])["home"]
    if p_mercado is None:
        print(f'{nombre}: sin cuotas de referencia (disponibles: {sorted(casas)})')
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
                p, nula, fuente = sin_margen(ref[(tipo, linea)])[lado], 0.0, f'casa {cfg["referencia"]}'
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
                f"🎯 {nombre}\n{ev.get('date', '')} (UTC)\n{tipo}: {quien}{detalle}\n"
                f"Cuota casa {cfg['casa']}: {cuota:.2f} | justa: {(1 - nula) / p:.2f}\n"
                f"Valor estimado: {ev_esp:+.1%} ({fuente})\nStake orientativo: {stake:.1%} del bank{analisis}"))
    return avisos


def main():
    """Una pasada y termina: prográmalo una vez al día."""
    if "--prueba" in sys.argv:
        telegram("✅ El bot de dardos está conectado a Telegram")
        print("Mensaje de prueba enviado")
        return
    if not KEY:
        sys.exit("Falta SPORTMICRO_API_KEY (secreto SPORTS_MICRO_API)")
    if "--crudo" in sys.argv:  # respuesta sin tratar, para revisar los campos
        partido = sys.argv[sys.argv.index("--crudo") + 1]
        for mercado in ("full-time-results", "asian-handicaps", "over-under"):
            print(f"== {mercado}")
            print(json.dumps(api(f"odds/{mercado}", [("match_id", f"eq.{partido}"),
                                                    ("is_live", "eq.false")]), indent=2))
        return
    eventos = proximos_partidos()
    if "--partidos" in sys.argv:
        for e in eventos: print(f'{e["id"]}  {e["date"]}  {e["home"]} vs {e["away"]}')
        return
    if "--mercados" in sys.argv:
        for e in eventos[:5]:  # prueba varios: no todos tienen cuotas
            casas = cuotas_ganador(e["id"])
            print(e["id"], f'{e["home"]} vs {e["away"]}', "" if casas else "(sin cuotas)")
            for casa, ms in casas.items():
                print("  casa", casa, ms[0]["odds"][0])
            if casas:
                return
        return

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
    # no gastamos llamadas en partidos sin formato anotado
    eventos = [e for e in eventos if f'{e["home"]} vs {e["away"]}' in cfg["partidos"]]
    print(f"Partidos a analizar: {len(eventos)}")
    for ev in eventos[:cfg["max_eventos"]]:
        try:
            casas = cuotas_ganador(ev["id"])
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
