"""Relevé du gardien, sans S3 : python test_releve.py (dans l'image du gardien, voir essai.sh)."""
import json
import tempfile
from collections import namedtuple
from datetime import UTC, datetime, timedelta
from pathlib import Path

import gardien

M = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
D = namedtuple("D", "total used free")


def v(le, taille=10, courant=True):
    return {"LastModified": le, "Size": taille, "IsLatest": courant}


def le(j, h, m=0):
    return datetime(2026, 12, j, h, m, tzinfo=UTC)


versions = {
    "config": [v(le(28, 8), 100)], "data/a": [v(le(28, 9), 5000)], "data/b": [v(le(29, 10), 300)],
    "data/vieux": [v(le(29, 11), 200, False)], "data/c": [v(le(30, 11), 7)],
    "locks/x": [v(le(29, 12), 999999)], "essai-1/snapshots/z": [v(le(29, 13), 999999)],
    "snapshots/1": [v(le(28, 20), 1)], "snapshots/2": [v(le(29, 6), 1, False)], "snapshots/3": [v(le(29, 18), 1)],
    "ca/snapshots/4": [v(le(30, 11, 30), 1)],
}
marqueurs = {"data/vieux": [v(le(29, 20))], "locks/x": [v(le(29, 12))]}
s, j = gardien.releve(versions, marqueurs, M)
assert s == {"dernier_instantane": le(30, 11, 30).isoformat(), "plus_ancien_instantane": le(28, 20).isoformat(),
             "instantanes_gardes": 3, "octets_recus_24h": 9, "instantanes_recus_24h": 2}, s
assert list(j) == ["2026-12-28", "2026-12-29"], j  # le jour en cours n'est jamais publié
assert j["2026-12-28"] == {"premier_jour": True, "instantanes_recus": 1, "octets_recus": 5101, "objets_effaces": 0,
                           "plus_long_silence_min": 720}, j
# Versions effacées comptées à leur arrivée ; verrous et essais ignorés ; silence de 6 h à 18 h
assert j["2026-12-29"] == {"premier_jour": False, "instantanes_recus": 2, "octets_recus": 502, "objets_effaces": 1,
                           "plus_long_silence_min": 720}, j
muet = gardien.releve({"snapshots/1": [v(le(27, 23), 1)]}, {}, M)[1]
assert [muet[x]["plus_long_silence_min"] for x in ("2026-12-28", "2026-12-29")] == [1440, 1440], muet
assert gardien.releve({}, {}, M) == ({"dernier_instantane": None, "plus_ancien_instantane": None, "instantanes_gardes": 0,
                                      "octets_recus_24h": 0, "instantanes_recus_24h": 0}, {})
vieux = gardien.releve({"snapshots/1": [v(M - timedelta(days=90))]}, {}, M)[1]
assert len(vieux) == 29 and not any(x["premier_jour"] for x in vieux.values()), len(vieux)

assert gardien.jours_avant_plein(5020, {"a": j}) == (502, 10.0)
assert gardien.jours_avant_plein(10**9, {"a": j}) == (502, None)  # au-delà du verrou : pas de date
assert gardien.jours_avant_plein(10, {"a": {"2026-12-28": j["2026-12-28"]}}) == (None, None)

# Effacement massif : 20 jours de ménage normal de restic (100 par jour, 1000 gardés) n'alertent pas ; tout effacer d'un coup, si
menage = {f"data/{i}": [v(M - timedelta(days=i, hours=1), 100, False)] for i in range(20)}
marques = {k: [v(x[0]["LastModified"])] for k, x in menage.items()}
garde = {"data/g": [v(M, 1000)], "snapshots/1": [v(M, 1)]}
liste, bloque, courant, efface, _ = gardien.alertes(menage | garde, marques, M)
assert (liste, bloque, courant, efface) == ([], False, 1001, 2000), (liste, bloque, courant, efface)
gros = {"data/gros": [v(le(28, 9), 5000, False)]}
for age, attendu in ((1, ["effacement_massif"]), (23, ["effacement_massif"]), (25, [])):
    assert gardien.alertes(garde | gros, {"data/gros": [v(M - timedelta(hours=age))]}, M)[0] == attendu, age

with tempfile.TemporaryDirectory() as d:
    gardien.ETAT = Path(d)
    etat = {"le": M.isoformat(), "reussi": False, "alertes": [], "serveurs": {
        "a": {"alertes": [], "octets_courants": 42}, "b": {"alertes": ["gardien_en_echec"]}}}
    for _ in range(2):
        gardien.publier(etat, {"a": s}, {"a": j}, D(100, 50, 50))
    lignes = [json.loads(x) for x in (Path(d) / "releve.jsonl").read_text().splitlines()]
    assert [x["type"] for x in lignes] == ["depot", "serveur", "serveur", "jour", "jour", "depot", "serveur", "serveur"]
    assert lignes[1]["octets_gardes"] == 42 and lignes[1]["lu"] is True
    assert lignes[2]["lu"] is False and "octets_gardes" not in lignes[2]  # illisible : aucun chiffre
    gardien.RELEVE_MAX = 10
    gardien.publier(etat, {"a": s}, {"a": j}, D(100, 50, 50))
    assert (Path(d) / "releve.jsonl.1").exists() and len((Path(d) / "releve.jsonl").read_text().splitlines()) == 3
print("relevé : bon")
