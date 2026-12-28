#!/usr/bin/env bash
# Usage : ./ajouter-serveur.sh NOM   (security-plane, secureshield, ca-manager…)
# Crée le bucket verrouillé, le compte limité et sa clé (secrets/serveurs/NOM.env, à porter sur le serveur, jamais affichée).
# Le compte ajoute, relit et pose des marques d'effacement ; il ne peut ni effacer une version ni toucher au verrou.
set -euo pipefail
cd "$(dirname "$0")"; umask 077
n="${1:?Usage : $0 NOM}"; [[ $n =~ ^[a-z][a-z0-9-]{2,40}$ ]] || { echo "Nom refusé : $n" >&2; exit 1; }
f="secrets/serveurs/$n.env"; [[ ! -e $f ]] || { echo "$n existe déjà : rien n'est écrasé." >&2; exit 1; }
mkdir -p secrets/serveurs
cle=$(openssl rand -hex 24)
docker compose exec -T -e C="$cle" -e N="$n" s3 sh -c \
  '"$(command -v versitygw || echo /usr/local/bin/versitygw)" admin -a "$ROOT_ACCESS_KEY" -s "$ROOT_SECRET_KEY" -er http://127.0.0.1:7071 create-user -a "$N" -s "$C" -r user' >/dev/null
docker compose run --rm -T --entrypoint python gardien -I - "$n" <<'P'
import json, os, sys
import boto3
from botocore.config import Config
n = sys.argv[1]
s3 = boto3.client("s3", endpoint_url=os.environ["S3_URL"], region_name="us-east-1", aws_access_key_id=os.environ["ROOT_ACCESS_KEY"],
                  aws_secret_access_key=os.environ["ROOT_SECRET_KEY"], config=Config(s3={"addressing_style": "path"}))
s3.create_bucket(Bucket=n, ObjectLockEnabledForBucket=True)
s3.put_object_lock_configuration(Bucket=n, ObjectLockConfiguration={"ObjectLockEnabled": "Enabled", "Rule": {
    "DefaultRetention": {"Mode": "COMPLIANCE", "Days": int(os.environ["VERROU_JOURS"])}}})
s3.put_bucket_policy(Bucket=n, Policy=json.dumps({"Version": "2012-10-17", "Statement": [
    {"Effect": "Allow", "Principal": {"AWS": [n]}, "Resource": f"arn:aws:s3:::{n}/*",
     "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"]},
    {"Effect": "Allow", "Principal": {"AWS": [n]}, "Resource": f"arn:aws:s3:::{n}", "Action": ["s3:ListBucket", "s3:GetBucketLocation"]}]}))
r = s3.get_object_lock_configuration(Bucket=n)["ObjectLockConfiguration"]["Rule"]["DefaultRetention"]
print(f"{n} : bucket verrouillé ({r['Mode']}, {r['Days']} jours)")
P
printf 'AWS_ACCESS_KEY_ID=%s\nAWS_SECRET_ACCESS_KEY=%s\n' "$n" "$cle" > "$f"
echo "Clé limitée : $f"
