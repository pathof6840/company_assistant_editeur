"""Gardien du dépôt immuable, toutes les 6 h, bucket par bucket (un bucket = un serveur).

1. Prolonge le verrou des objets COURANTS : un paquet restic ancien peut encore servir à la sauvegarde d'aujourd'hui.
   Garantie : un objet effacé reste récupérable GARANTIE_JOURS au moins.
2. Purge les versions effacées dont le verrou a expiré (le serveur S3 refuse les autres).
3. Signale : effacement massif, plus aucun instantané, sauvegarde muette, disque. Pour les deux premiers, la purge du bucket
   s'arrête jusqu'à ce qu'une personne crée /etat/reprendre-<bucket>.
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
MUETTE = timedelta(hours=float(os.environ.get("MUETTE_HEURES", "3")))
DISQUE = float(os.environ.get("DISQUE_POURCENT", "80"))


def client():
    return boto3.client("s3", endpoint_url=os.environ["S3_URL"], region_name="us-east-1",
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
    # Un objet récrit par-dessus : restic ne le fait jamais, c'est une altération
    recrits = [k for k, vs in utiles.items() if len(vs) > 1 and any(v["IsLatest"] for v in vs)]
    photos = {k: vs for k, vs in utiles.items() if "/snapshots/" in f"/{k}"}
    actuelles = [v for vs in photos.values() for v in vs if v["IsLatest"]]
    liste, bloque = [], False
    if efface > courant and efface > 0:
        liste.append("effacement_massif"); bloque = True
    if photos and not actuelles:
        liste.append("aucun_instantane"); bloque = True
    if recrits:
        liste.append("objets_recrits"); bloque = True
    if actuelles and maintenant - max(v["LastModified"] for v in actuelles) > MUETTE:
        liste.append("sauvegarde_muette")
    return liste, bloque, courant, efface, max((v["LastModified"] for v in actuelles), default=None)


def passer(s3, bucket, maintenant):
    versions, marqueurs = lire(s3, bucket)
    liste, bloque, courant, efface, derniere = alertes(versions, marqueurs, maintenant)
    reprise = ETAT / f"reprendre-{bucket}"
    purge = not bloque or reprise.exists()
    prolonges = purges = 0
    for cle, vs in versions.items():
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
    if reprise.exists():
        reprise.unlink()
    return {"alertes": liste, "purge_bloquee": not purge, "octets_courants": courant, "octets_effaces_recuperables": efface,
            "dernier_instantane": derniere and derniere.isoformat(), "verrous_prolonges": prolonges, "versions_purgees": purges}


def passage():
    maintenant, s3 = datetime.now(UTC), client()
    disque = shutil.disk_usage("/donnees")
    pourcent = round(100 * (disque.total - disque.free) / disque.total, 1)
    etat = {"le": maintenant.isoformat(), "reussi": True, "disque_pourcent": pourcent,
            "alertes": ["disque"] if pourcent >= DISQUE else [], "serveurs": {}}
    for b in s3.list_buckets().get("Buckets", []):
        try:
            etat["serveurs"][b["Name"]] = passer(s3, b["Name"], maintenant)
        except Exception as e:  # un bucket en échec n'arrête pas les autres
            etat["reussi"] = False
            etat["serveurs"][b["Name"]] = {"alertes": ["gardien_en_echec"], "erreur": type(e).__name__}
    tmp = ETAT / "etat.json.tmp"
    tmp.write_text(json.dumps(etat, indent=2))
    tmp.replace(ETAT / "etat.json")
    print(json.dumps(etat), flush=True)
    return etat["reussi"]


if __name__ == "__main__":
    if "--une-fois" in sys.argv:
        sys.exit(0 if passage() else 1)
    while True:
        try:
            passage()
        except Exception as e:
            print(json.dumps({"reussi": False, "erreur": type(e).__name__}), flush=True)
            time.sleep(300)
            continue
        time.sleep(6 * 3600)
