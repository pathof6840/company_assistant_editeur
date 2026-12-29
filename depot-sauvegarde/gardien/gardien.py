"""Gardien du dépôt immuable, bucket par bucket (un bucket = un serveur). Entretien (1 et 2) toutes les 6 h ; contrôle et
relevé (3 et 4) toutes les heures.

1. Prolonge le verrou des objets COURANTS : un paquet restic ancien peut encore servir à la sauvegarde d'aujourd'hui.
   Garantie : un objet effacé reste récupérable GARANTIE_JOURS au moins.
2. Purge les versions effacées dont le verrou a expiré (le serveur S3 refuse les autres).
3. Signale : effacement massif (sur 24 h, puis gardé jusqu'à la reprise par une personne), plus aucun instantané, sauvegarde muette, disque. Pour les deux premiers, la purge du bucket
   s'arrête jusqu'à ce qu'une personne crée /etat/reprendre-<bucket>.
4. Publie /etat/releve.jsonl (README, « Relevé ») : dates, tailles et nombres seulement, pour le menu « Sauvegardes ».
Ne lit jamais le contenu : les clés de déchiffrement ne sont pas ici. État sans contenu : /etat/etat.json.
"""
import json
import os
import shutil
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

ETAT = Path("/etat")
VERROU = timedelta(days=int(os.environ.get("VERROU_JOURS", "35")))
GARANTIE = timedelta(days=int(os.environ.get("GARANTIE_JOURS", "30")))
MASSIF = timedelta(hours=24)  # plus long, les effacements normaux de restic finiraient par dépasser le contenu gardé
MUETTE = timedelta(hours=float(os.environ.get("MUETTE_HEURES", "3")))
DISQUE = float(os.environ.get("DISQUE_POURCENT", "80"))
ENTRETIEN_TOUS_LES = 6  # passages horaires
HISTORIQUE_JOURS = 30  # au-delà, des versions effacées ont pu être purgées : le compte d'un jour serait faux
RELEVE_MAX = 5_000_000  # octets, puis un seul ancien fichier gardé


def client():
    return boto3.client("s3", endpoint_url=os.environ["S3_URL"], region_name="secope01",
                        aws_access_key_id=os.environ["ROOT_ACCESS_KEY"], aws_secret_access_key=os.environ["ROOT_SECRET_KEY"],
                        config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 5}))


def verrou(s3, bucket, cle, version):
    try:
        return s3.get_object_retention(Bucket=bucket, Key=cle, VersionId=version)["Retention"]["RetainUntilDate"]
    except ClientError as e:
        if e.response["Error"]["Code"] in ("NoSuchObjectLockConfiguration", "ObjectLockConfigurationNotFoundError"):
            return None
        raise


def lire(s3, bucket):
    versions, marqueurs = defaultdict(list), defaultdict(list)
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket):
        for v in page.get("Versions", []):
            versions[v["Key"]].append(v)
        for m in page.get("DeleteMarkers", []):
            marqueurs[m["Key"]].append(m)
    return versions, marqueurs


def alertes(versions, marqueurs, maintenant):
    """(alertes, purge bloquée). Les verrous de restic (locks/) sont effacés à chaque passage : ignorés."""
    utiles = {k: vs for k, vs in versions.items() if "/locks/" not in f"/{k}"}
    courant = sum(v["Size"] for vs in utiles.values() for v in vs if v["IsLatest"])
    recents = {k for k, ms in marqueurs.items() for m in ms if m["IsLatest"] and maintenant - m["LastModified"] < GARANTIE}
    efface = sum(max(v["Size"] for v in vs) for k, vs in utiles.items() if k in recents)
    du_jour = {k for k, ms in marqueurs.items() for m in ms if m["IsLatest"] and maintenant - m["LastModified"] < MASSIF}
    efface_jour = sum(max(v["Size"] for v in vs) for k, vs in utiles.items() if k in du_jour)
    # Un objet récrit par-dessus : restic ne le fait jamais, c'est une altération
    recrits = [k for k, vs in utiles.items() if len(vs) > 1 and any(v["IsLatest"] for v in vs)]
    photos = {k: vs for k, vs in utiles.items() if "/snapshots/" in f"/{k}"}
    actuelles = [v for vs in photos.values() for v in vs if v["IsLatest"]]
    liste, bloque = [], False
    if efface_jour > courant:
        liste.append("effacement_massif"); bloque = True
    if photos and not actuelles:
        liste.append("aucun_instantane"); bloque = True
    if recrits:
        liste.append("objets_recrits"); bloque = True
    if actuelles and maintenant - max(v["LastModified"] for v in actuelles) > MUETTE:
        liste.append("sauvegarde_muette")
    return liste, bloque, courant, efface, max((v["LastModified"] for v in actuelles), default=None)


def _utile(cle):
    """Ni verrous de restic, ni dépôts d'essai (essai-*) : la vraie sauvegarde seulement."""
    return "/locks/" not in f"/{cle}" and not cle.startswith("essai-")


def releve(versions, marqueurs, maintenant):
    """Relevé d'un serveur : (ligne « serveur », {jour UTC terminé: ligne « jour »}). Un objet compte le jour de son arrivée."""
    objets = [(k, v) for k, vs in versions.items() if _utile(k) for v in vs]
    photos = sorted(v["LastModified"] for k, v in objets if "/snapshots/" in f"/{k}")
    gardees = sorted(v["LastModified"] for k, v in objets if "/snapshots/" in f"/{k}" and v["IsLatest"])
    effaces = [m["LastModified"] for k, ms in marqueurs.items() if _utile(k) for m in ms]
    depuis = maintenant - timedelta(hours=24)
    serveur = {"dernier_instantane": photos[-1].isoformat() if photos else None,
               "plus_ancien_instantane": gardees[0].isoformat() if gardees else None, "instantanes_gardes": len(gardees),
               "octets_recus_24h": sum(v["Size"] for _, v in objets if v["LastModified"] >= depuis),
               "instantanes_recus_24h": sum(d >= depuis for d in photos)}
    jours, debut = {}, min((v["LastModified"] for _, v in objets), default=None)
    if debut is None:
        return serveur, jours
    jour = max(debut.date(), (maintenant - timedelta(days=HISTORIQUE_JOURS)).date() + timedelta(days=1))
    while jour < maintenant.date():
        a = datetime(jour.year, jour.month, jour.day, tzinfo=UTC); b = a + timedelta(days=1)
        # Bornes du jour comprises, sinon un serveur muet dès midi n'aurait pas de trou ; le premier jour part de l'arrivée
        reperes = [max(a, debut), *(d for d in photos if a <= d < b), b]
        jours[jour.isoformat()] = {
            "premier_jour": jour == debut.date(), "instantanes_recus": sum(a <= d < b for d in photos),
            "octets_recus": sum(v["Size"] for _, v in objets if a <= v["LastModified"] < b),
            "objets_effaces": sum(a <= d < b for d in effaces),
            "plus_long_silence_min": round(max((y - x).total_seconds() for x, y in zip(reperes, reperes[1:], strict=False)) / 60)}
        jour += timedelta(days=1)
    return serveur, jours


def jours_avant_plein(libre, jours):
    """Au rythme moyen des 7 derniers jours entiers, premier envoi exclu. (moyenne, jours) : None = pas encore calculable.
    Au-delà de VERROU, aucune date : les anciens objets commencent alors à libérer de la place."""
    par_jour = defaultdict(int)
    for lignes in jours.values():
        for j, ligne in lignes.items():
            if not ligne["premier_jour"]:
                par_jour[j] += ligne["octets_recus"]
    derniers = [par_jour[j] for j in sorted(par_jour)[-7:]]
    if not derniers:
        return None, None
    moyenne = round(sum(derniers) / len(derniers))
    reste = libre / moyenne if moyenne else None
    return moyenne, round(reste, 1) if reste is not None and reste <= VERROU.days else None


def publier(etat, serveurs, jours, disque):
    """Ajoute au journal : une ligne « depot », une par serveur, et une seule fois chaque jour terminé de chaque serveur."""
    memo, journal = ETAT / "releve-jours.json", ETAT / "releve.jsonl"
    try:
        publies = set(json.loads(memo.read_text()))
    except (OSError, ValueError):
        publies = set()
    moyenne, reste = jours_avant_plein(disque.free, jours)
    commun = {"schema": "depot-sauvegarde/1", "le": etat["le"]}
    lignes = [commun | {"type": "depot", "reussi": etat["reussi"], "alertes": etat["alertes"], "octets_total": disque.total,
                        "octets_libres": disque.free, "octets_par_jour": moyenne, "jours_avant_plein": reste}]
    for nom, s in etat["serveurs"].items():
        # Bucket illisible : « lu » faux et aucun chiffre, jamais les anciens
        lignes.append(commun | {"type": "serveur", "serveur": nom, "lu": nom in serveurs, "alertes": s["alertes"],
                                **({"octets_gardes": s["octets_courants"]} | serveurs[nom] if nom in serveurs else {})})
    nouveaux = [(n, j) for n in jours for j in jours[n] if f"{n}/{j}" not in publies]
    lignes += [commun | {"type": "jour", "serveur": n, "jour": j} | jours[n][j] for n, j in nouveaux]
    if journal.exists() and journal.stat().st_size > RELEVE_MAX:
        journal.replace(ETAT / "releve.jsonl.1")
    with journal.open("a", encoding="utf-8") as f:
        f.write("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lignes))
    limite = (datetime.fromisoformat(etat["le"]) - timedelta(days=HISTORIQUE_JOURS + 2)).date().isoformat()
    garder = {p for p in publies if p.rsplit("/", 1)[1] >= limite} | {f"{n}/{j}" for n, j in nouveaux}
    tmp = ETAT / "releve-jours.json.tmp"
    tmp.write_text(json.dumps(sorted(garder)))
    tmp.replace(memo)


def passer(s3, bucket, maintenant, entretien=True, releves=None):
    versions, marqueurs = lire(s3, bucket)
    if releves is not None:
        releves[bucket] = releve(versions, marqueurs, maintenant)
    liste, bloque, courant, efface, derniere = alertes(versions, marqueurs, maintenant)
    reprise, massif = ETAT / f"reprendre-{bucket}", ETAT / f"massif-{bucket}"
    # Passé 24 h, l'alerte ne s'éteint pas seule : elle attend une personne
    if "effacement_massif" in liste:
        massif.touch()
    elif massif.exists():
        liste.append("effacement_massif"); bloque = True
    purge = not bloque or reprise.exists()
    prolonges = purges = 0
    for cle, vs in versions.items() if entretien else ():
        for v in vs:
            if v["IsLatest"]:
                if "/locks/" in f"/{cle}":
                    continue
                fin = verrou(s3, bucket, cle, v["VersionId"])
                if fin is None or fin < maintenant + GARANTIE:
                    s3.put_object_retention(Bucket=bucket, Key=cle, VersionId=v["VersionId"],
                                            Retention={"Mode": "COMPLIANCE", "RetainUntilDate": maintenant + VERROU})
                    prolonges += 1
            elif purge:
                fin = verrou(s3, bucket, cle, v["VersionId"])
                if fin is not None and fin < maintenant:  # sans verrou connu : on ne touche pas
                    s3.delete_object(Bucket=bucket, Key=cle, VersionId=v["VersionId"])
                    v["purgee"] = True
                    purges += 1
        if purge and all(v.get("purgee") for v in vs):
            for m in marqueurs.get(cle, []):
                s3.delete_object(Bucket=bucket, Key=cle, VersionId=m["VersionId"])
    if entretien and reprise.exists():
        reprise.unlink()
        massif.unlink(missing_ok=True)
    return {"alertes": liste, "purge_bloquee": not purge, "octets_courants": courant, "octets_effaces_recuperables": efface,
            "dernier_instantane": derniere and derniere.isoformat(), "verrous_prolonges": prolonges, "versions_purgees": purges}


def passage(entretien=True):
    maintenant, s3 = datetime.now(UTC), client()
    disque = shutil.disk_usage("/donnees")
    pourcent = round(100 * (disque.total - disque.free) / disque.total, 1)
    etat = {"le": maintenant.isoformat(), "reussi": True, "entretien": entretien, "disque_pourcent": pourcent,
            "alertes": ["disque"] if pourcent >= DISQUE else [], "serveurs": {}}
    releves = {}
    for b in s3.list_buckets().get("Buckets", []):
        try:
            etat["serveurs"][b["Name"]] = passer(s3, b["Name"], maintenant, entretien, releves)
        except Exception as e:  # un bucket en échec n'arrête pas les autres
            etat["reussi"] = False
            releves.pop(b["Name"], None)
            etat["serveurs"][b["Name"]] = {"alertes": ["gardien_en_echec"], "erreur": type(e).__name__}
    tmp = ETAT / "etat.json.tmp"
    tmp.write_text(json.dumps(etat, indent=2))
    tmp.replace(ETAT / "etat.json")
    print(json.dumps(etat), flush=True)
    publier(etat, {n: s for n, (s, _) in releves.items()}, {n: j for n, (_, j) in releves.items()}, disque)
    return etat["reussi"]


if __name__ == "__main__":
    if "--une-fois" in sys.argv:
        sys.exit(0 if passage() else 1)
    tour = 0
    while True:
        try:
            passage(entretien=tour % ENTRETIEN_TOUS_LES == 0)
        except Exception as e:
            print(json.dumps({"reussi": False, "erreur": type(e).__name__}), flush=True)
            time.sleep(300)
            continue
        tour += 1
        time.sleep(3600)
