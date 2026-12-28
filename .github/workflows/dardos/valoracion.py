"""Valoración Elo de jugadores con los resultados de resultados.csv."""
import csv
import os
import unicodedata

MIN_PARTIDOS = 10
K = 24


def cargar(ruta="resultados.csv"):
    """Elo a partir de tu registro: fecha,local,visitante,gana_local (1 o 0)."""
    if not os.path.exists(ruta):
        return {}
    with open(ruta, encoding="utf-8") as f:
        return calcular([r["fecha"], r["local"], r["visitante"], int(r["gana_local"])]
                        for r in csv.DictReader(f))


def normalizar(nombre):
    """Iguala nombres entre APIs: "Apellido, Nombre", tildes y mayúsculas."""
    if "," in nombre:
        apellido, pila = nombre.split(",", 1)
        nombre = f"{pila} {apellido}"
    sin = unicodedata.normalize("NFKD", nombre).encode("ascii", "ignore").decode()
    return " ".join(sin.lower().split())


def calcular(partidos):
    """{jugador: [elo, partidos]}"""
    elo = {}
    for _, local, visit, gana_local in sorted(partidos):
        a, b = elo.setdefault(normalizar(local), [1500.0, 0]), elo.setdefault(normalizar(visit), [1500.0, 0])
        delta = K * (gana_local - 1 / (1 + 10 ** ((b[0] - a[0]) / 400)))
        a[0] += delta; b[0] -= delta
        a[1] += 1; b[1] += 1
    return elo


def probabilidad(elo, local, visit):
    a, b = elo.get(normalizar(local)), elo.get(normalizar(visit))
    if not a or not b or min(a[1], b[1]) < MIN_PARTIDOS:
        return None
    return 1 / (1 + 10 ** ((b[0] - a[0]) / 400))


def nivel(p):
    favorito = max(p, 1 - p)
    if favorito >= 0.70: return "superioridad clara"
    if favorito >= 0.60: return "superioridad ligera"
    return "igualados"


def ventaja_estadistica(a, b):
    """Ventaja en el modelo de legs según medias y dobles (pesos sin calibrar)."""
    n = min(a["partidos"], b["partidos"])
    if n < MIN_PARTIDOS:
        return None
    media = lambda j: 0.7 * j["media_12m"] + 0.3 * j["media_reciente"]
    x = 0.08 * (media(a) - media(b)) + 0.02 * (a["checkout"] - b["checkout"])
    return x * n / (n + 15)
