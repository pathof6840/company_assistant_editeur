"""Vérifications du dépôt jetable (lancé par essai.sh)."""
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

sys.path.insert(0, "/")
import gardien  # noqa: E402

echecs = 0


def c(cle, secret):
    return boto3.client("s3", endpoint_url=os.environ["S3_URL"], region_name="secope01", aws_access_key_id=cle,
                        aws_secret_access_key=secret, config=Config(s3={"addressing_style": "path"}))


def ok(nom, vrai):
    global echecs
    echecs += not vrai
    print(("ok    " if vrai else "ÉCHEC ") + nom)


def refuse(nom, f, **k):
    try:
        f(**k)
        ok(nom, False)
    except ClientError as e:
        ok(f"{nom} ({e.response['Error']['Code']})", e.response["ResponseMetadata"]["HTTPStatusCode"] == 403)


r = c(os.environ["ROOT_ACCESS_KEY"], os.environ["ROOT_SECRET_KEY"])
a, b = c("serveur-a", os.environ["CLE_A"]), c("serveur-b", os.environ["CLE_B"])
A = "serveur-a"
an = datetime.now(UTC)


def bref(cle, corps, s=8):  # verrou de quelques secondes, pour ne pas attendre 35 jours
    return r.put_object(Bucket=A, Key=cle, Body=corps, ObjectLockMode="COMPLIANCE",
                        ObjectLockRetainUntilDate=datetime.now(UTC) + timedelta(seconds=s))["VersionId"]


# Clé du serveur
v = a.put_object(Bucket=A, Key="d/data/gros", Body=b"x" * 50_000)["VersionId"]
ok("le serveur ajoute et relit", a.get_object(Bucket=A, Key="d/data/gros")["Body"].read() == b"x" * 50_000)
fin = gardien.verrou(r, A, "d/data/gros", v)
ok("verrou posé d'office, 35 jours", timedelta(days=34) < fin - an < timedelta(days=36))
refuse("serveur : effacer une version", a.delete_object, Bucket=A, Key="d/data/gros", VersionId=v)
refuse("racine : effacer une version verrouillée", r.delete_object, Bucket=A, Key="d/data/gros", VersionId=v)
refuse("racine : raccourcir le verrou", r.put_object_retention, Bucket=A, Key="d/data/gros", VersionId=v,
       Retention={"Mode": "COMPLIANCE", "RetainUntilDate": an + timedelta(days=1)})
refuse("serveur : changer la règle du verrou", a.put_object_lock_configuration, Bucket=A,
       ObjectLockConfiguration={"ObjectLockEnabled": "Enabled"})
refuse("serveur : changer les droits", a.delete_bucket_policy, Bucket=A)
refuse("serveur : verrouiller pour dix ans", a.put_object_retention, Bucket=A, Key="d/data/gros", VersionId=v,
       Retention={"Mode": "COMPLIANCE", "RetainUntilDate": an + timedelta(days=3650)})
refuse("un autre serveur : lire", b.get_object, Bucket=A, Key="d/data/gros")
refuse("un autre serveur : lister", b.list_objects_v2, Bucket=A)
refuse("un autre serveur : écrire", b.put_object, Bucket=A, Key="z", Body=b"z")

# Gardien : vie normale
a.put_object(Bucket=A, Key="d/snapshots/1", Body=b"s")
v_c = bref("d/data/courant", b"c" * 1000)
bref("d/data/perime", b"p" * 1000)
a.put_object(Bucket=A, Key="d/data/recent", Body=b"r" * 1000)
for k in ("d/data/perime", "d/data/recent"):
    a.delete_object(Bucket=A, Key=k)
time.sleep(9)
e = gardien.passer(r, A, datetime.now(UTC))
ok("vie normale : aucune alerte", e["alertes"] == [])
ok("verrou expirant prolongé", gardien.verrou(r, A, "d/data/courant", v_c) - an > timedelta(days=34))
vs, ms = gardien.lire(r, A)
ok("effacé et expiré : purgé, marque comprise", "d/data/perime" not in vs and "d/data/perime" not in ms)
ok("effacé mais verrouillé : gardé", "d/data/recent" in vs)
ok("second passage : rien à faire", (lambda x: (x["verrous_prolonges"], x["versions_purgees"]) == (0, 0))(gardien.passer(r, A, datetime.now(UTC))))
ok("silence de 4 h signalé", gardien.passer(r, A, datetime.now(UTC) + timedelta(hours=4))["alertes"] == ["sauvegarde_muette"])

# Attaque avec la clé du serveur
bref("d/data/attaque", b"q" * 60_000)
time.sleep(9)
for o in a.list_objects_v2(Bucket=A)["Contents"]:
    a.delete_object(Bucket=A, Key=o["Key"])
ok("attaque : tout semble effacé", a.list_objects_v2(Bucket=A)["KeyCount"] == 0)
e = gardien.passer(r, A, datetime.now(UTC))
ok("attaque signalée, purge arrêtée", {"effacement_massif", "aucun_instantane"} <= set(e["alertes"]) and e["purge_bloquee"])
e = gardien.passer(r, A, datetime.now(UTC) + timedelta(hours=30))
ok("30 h plus tard, toujours signalée", "effacement_massif" in e["alertes"] and e["purge_bloquee"])
vs, ms = gardien.lire(r, A)
ok("même la version au verrou expiré est gardée", "d/data/attaque" in vs)
for k, m in ms.items():
    for x in m:
        r.delete_object(Bucket=A, Key=k, VersionId=x["VersionId"])
ok("rétabli en retirant les marques", a.get_object(Bucket=A, Key="d/data/gros")["Body"].read() == b"x" * 50_000)
a.put_object(Bucket=A, Key="d/data/gros", Body=b"faux")
ok("objet récrit : signalé", "objets_recrits" in gardien.passer(r, A, datetime.now(UTC))["alertes"])
r.delete_object(Bucket=A, Key="d/data/attaque")
Path(f"/etat/reprendre-{A}").touch()
e = gardien.passer(r, A, datetime.now(UTC))
ok("reprise par une personne, une seule fois", not e["purge_bloquee"] and not Path(f"/etat/reprendre-{A}").exists() and not Path(f"/etat/massif-{A}").exists())
ok("passage complet et état écrit", gardien.passage() and Path("/etat/etat.json").exists())
print("ÉCHECS :", echecs)
sys.exit(1 if echecs else 0)
