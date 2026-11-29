"""Wie wahrscheinlich ist ein starker Kurssprung in den nächsten 5 Handelstagen?

Gezählt wird an alten Aktienkursen: Wie oft stand der Kurs bei vergleichbarer Lage 5 Tage
später mindestens SPRUNG höher (und wie oft genauso viel tiefer)? Lage = übliche Schwankung
der Aktie, Marktangst (VIX am Vortag) und Bewegung der letzten 5 Tage.
Nachrichten fließen NICHT in die Zahl ein: Dafür gibt es keine alten Daten zum Prüfen.
"""
from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import config
import daten
import strategie

SPRUNG = 0.05
DAUER = 5
GLAETTUNG = 200  # kleine Gruppen werden zum Wert der gröberen Gruppe hingezogen
SCHWANKUNG = [0.015, 0.025, 0.035, 0.05, 0.065, 0.085]  # übliche Tagesspanne
ANGST = [15, 20, 30]                      # VIX
TOP = 25
STUFEN = [0.0, 0.05, 0.10, 0.20, 0.30, 1.01]


def vortag(vix, datum):
    """Letzter VIX-Schlusskurs VOR dem Datum (kein Blick in die Zukunft)."""
    i = bisect_left(vix[0], datum) - 1
    return vix[1][i] if i >= 0 else None


def lage(m, angst):
    bewegung = m["r5"] * m["c"] / m["atr"]
    return (bisect_right(SCHWANKUNG, m["atr"] / m["c"]), bisect_right(ANGST, angst),
            0 if bewegung < -2 else 2 if bewegung > 2 else 1)


def zaehlen(faelle):
    """Zählt je Gruppe: [Fälle, Sprünge hoch, Sprünge runter]; grob -> fein."""
    tabelle = {}
    for _, l, hoch, tief in faelle:
        for tiefe in range(4):
            z = tabelle.setdefault(l[:tiefe], [0, 0, 0])
            z[0] += 1
            z[1] += hoch
            z[2] += tief
    return tabelle


def schaetzen(tabelle, l):
    n, h, t = tabelle[()]
    hoch, tief, faelle = h / n, t / n, n
    for tiefe in range(1, 4):
        n, h, t = tabelle.get(l[:tiefe], (0, 0, 0))
        hoch = (h + GLAETTUNG * hoch) / (n + GLAETTUNG)
        tief = (t + GLAETTUNG * tief) / (n + GLAETTUNG)
        if n:
            faelle = n
    return hoch, tief, faelle


def sammeln(kurse, vix):
    faelle = []
    for tage in kurse.values():
        werte = strategie.merkmale(tage)
        for i in range(201, len(tage) - DAUER):
            angst = vortag(vix, tage[i]["d"])
            if angst is None:
                continue
            r = tage[i + DAUER]["c"] / tage[i]["c"] - 1
            faelle.append((tage[i]["d"], lage(werte[i], angst), r >= SPRUNG, r <= -SPRUNG))
    return faelle


def pruefen(faelle):
    """Auf alten Daten zählen, auf neueren kontrollieren: Stimmt die Vorhersage?"""
    daten = sorted(f[0] for f in faelle)
    trennung = daten[int(len(daten) * 0.65)]
    tabelle = zaehlen([f for f in faelle if f[0] < trennung])
    stufen = [[0, 0.0, 0] for _ in STUFEN[:-1]]
    for d, l, hoch, _ in faelle:
        if d < trennung:
            continue
        p = schaetzen(tabelle, l)[0]
        s = stufen[bisect_right(STUFEN, p) - 1]
        s[0] += 1
        s[1] += p
        s[2] += hoch
    return trennung, [{"n": n, "gesagt": p / n, "passiert": h / n} for n, p, h in stufen if n >= 100]


def tabelle_bauen(kurse, vix):
    faelle = sammeln(kurse, vix)
    trennung, probe = pruefen(faelle)
    t = zaehlen(faelle)
    return {"tabelle": {",".join(map(str, k)): v for k, v in t.items()}, "trennung": trennung,
            "probe": probe, "stand": date.today().isoformat()}


def heute(alle, vix, modell):
    """Aktuelle Aktien mit der höchsten Chance auf einen Sprung."""
    tabelle = {tuple(int(x) for x in k.split(",") if x): v for k, v in modell["tabelle"].items()}
    liste = []
    for symbol, (tage, preis, waehrung) in alle.items():
        if symbol in config.KRYPTO or len(tage) < 260:
            continue
        if (date.today() - date.fromisoformat(tage[-1]["d"])).days > 4:
            continue
        m = strategie.merkmale(tage)[-1]
        angst = vortag(vix, "9999")
        hoch, tief, n = schaetzen(tabelle, lage(m, angst))
        liste.append({"symbol": symbol, "firma": config.AKTIEN[symbol], "hoch": hoch, "tief": tief, "n": n,
                      "schwankung": m["atr"] / m["c"], "r5": m["r5"], "tag": tage[-1]["d"]})
    # Gleiche Gruppe = gleiche Zahl: dann die stärker schwankende zuerst.
    liste.sort(key=lambda x: (x["hoch"], x["schwankung"]), reverse=True)
    allgemein = tabelle[()]
    return {"sprung": SPRUNG, "dauer": DAUER, "schnitt": allgemein[1] / allgemein[0],
            "probe": modell["probe"], "trennung": modell["trennung"], "liste": liste[:TOP]}


PRO_TAG = 10          # so viele Vorhersagen je Signaltag werden festgehalten und später geprüft
LERN_GEWICHT = 10     # so viele "erwartete Treffer" Vorsprung hat die alte Statistik
MARKT = {"^VIX": "Marktangst (VIX)", "^GSPC": "USA (S&P 500)", "^GDAXI": "Deutschland (DAX)"}


def news_art(gut, schlecht):
    return "gut" if gut > schlecht else "schlecht" if schlecht > gut else "neutral"


def pruefen_offene(alle, journal):
    """Ist die Vorhersage nach DAUER Handelstagen eingetroffen?"""
    for v in journal:
        if "r" in v or v["symbol"] not in alle:
            continue
        tage = alle[v["symbol"]][0]
        i = next((n for n, t in enumerate(tage) if t["d"] == v["tag"]), None)
        if i is None or i + DAUER >= len(tage):
            continue
        r = tage[i + DAUER]["c"] / tage[i]["c"] - 1  # beide Kurse aus denselben Daten (Splits)
        v.update(r=r, hoch=r >= SPRUNG, runter=r <= -SPRUNG, geprueft=tage[i + DAUER]["d"])


def faktor(journal, art):
    """Aus Fehlern lernen: Kamen Sprünge seltener als gesagt, werden neue Zahlen gesenkt."""
    fertig = [v for v in journal if "r" in v and (art is None or v["news"] == art)]
    erwartet = sum(v["p_roh"] for v in fertig)
    return _begrenzt((LERN_GEWICHT + sum(v["hoch"] for v in fertig)) / (LERN_GEWICHT + erwartet))


def _begrenzt(f):
    """Höchstens halbieren oder um die Hälfte erhöhen: wenige Tage können Zufall sein."""
    return min(1.5, max(0.5, f))


def korrigiert(p, journal, art):
    # Erst alle Ergebnisse, dann zusätzlich der Unterschied je Nachrichtenlage.
    gesamt = faktor(journal, None)
    gruppe = [v for v in journal if "r" in v and v["news"] == art]
    erwartet = sum(v["p_roh"] for v in gruppe) * gesamt
    eigen = (LERN_GEWICHT + sum(v["hoch"] for v in gruppe)) / (LERN_GEWICHT + erwartet)
    return min(0.95, p * _begrenzt(gesamt * _begrenzt(eigen)))


def bilanz(journal):
    def werte(l):
        n = len(l)
        return {"n": n, "gesagt": sum(v["p"] for v in l) / n if n else 0,
                "hoch": sum(v["hoch"] for v in l), "runter": sum(v["runter"] for v in l),
                "schnitt": sum(v["r"] for v in l) / n if n else 0}
    fertig = [v for v in journal if "r" in v]
    return {"gesamt": werte(fertig), "offen": len(journal) - len(fertig),
            "news": {a: werte([v for v in fertig if v["news"] == a]) for a in ("gut", "neutral", "schlecht")},
            "letzte": sorted(fertig, key=lambda v: v["geprueft"], reverse=True)[:30],
            "wartend": [v for v in journal if "r" not in v][::-1][:30]}


def _nachrichten(x):
    try:
        return daten.nachrichten(x["symbol"], x["firma"])
    except Exception as fehler:
        print("Newsfehler", x["symbol"], fehler)
        return None


def lauf(alle, modell, vix, journal, ablage):
    """Prüft alte Vorhersagen, erstellt die aktuelle Liste und hält neue fest."""
    pruefen_offene(alle, journal)
    h = heute(alle, vix, modell)
    # Nachrichten je Wert und Signaltag nur einmal holen.
    cache = ablage.get("news", {})
    fehlt = [x for x in h["liste"] if f"{x['symbol']} {x['tag']}" not in cache]
    with ThreadPoolExecutor(5) as pool:
        for x, news in zip(fehlt, pool.map(_nachrichten, fehlt)):
            if news is not None:
                cache[f"{x['symbol']} {x['tag']}"] = {
                    "gut": sum(n["wert"] > 0 for n in news), "schlecht": sum(n["wert"] < 0 for n in news),
                    "titel": [{k: n[k] for k in ("titel", "link", "wert")} for n in news[:3]]}
    bekannt = {(v["symbol"], v["tag"]) for v in journal}
    neu_je_tag = {}
    for v in journal:
        neu_je_tag[v["tag"]] = neu_je_tag.get(v["tag"], 0) + 1
    for x in h["liste"]:
        news = cache.get(f"{x['symbol']} {x['tag']}")
        x["news"] = news
        art = news_art(news["gut"], news["schlecht"]) if news else "neutral"
        x["hoch_alt"], x["hoch"] = x["hoch"], korrigiert(x["hoch"], journal, art)
        # Festgehalten wird nur mit Nachrichten, höchstens PRO_TAG je Signaltag.
        if news and (x["symbol"], x["tag"]) not in bekannt and neu_je_tag.get(x["tag"], 0) < PRO_TAG:
            journal.append({"symbol": x["symbol"], "firma": x["firma"], "tag": x["tag"], "p": x["hoch"],
                            "p_roh": x["hoch_alt"], "tief": x["tief"], "news": art,
                            "erstellt": date.today().isoformat()})
            neu_je_tag[x["tag"]] = neu_je_tag.get(x["tag"], 0) + 1
    h["liste"].sort(key=lambda x: (x["hoch"], x["schwankung"]), reverse=True)
    aktuell = {f"{x['symbol']} {x['tag']}" for x in h["liste"]}
    return h, {"news": {k: v for k, v in cache.items() if k in aktuell}}


def marktlage():
    lage_ = []
    for symbol, name in MARKT.items():
        tage, preis, _ = daten.kurse(symbol, "2y")
        c = [t["c"] for t in tage]
        lage_.append({"name": name, "wert": preis, "woche": preis / c[-5] - 1,
                      "ueber200": preis > sum(c[-200:]) / 200, "vix": symbol == "^VIX"})
    return lage_
