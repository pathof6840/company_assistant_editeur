#!/usr/bin/env bash
# Restaure le dernier instantané dans un volume jetable et vérifie qu'il sert vraiment. Aucun service en marche n'est touché :
# les conteneurs d'essai n'ont aucun réseau, sauf restic, qui lit le dépôt.
set -Eeuo pipefail
cd "$(dirname "$0")"; umask 077
V=essai-restauration; P=essai-restauration-pg; ko=0
! docker volume inspect $V >/dev/null 2>&1 || { echo "Un essai est déjà là : $V"; exit 1; }
fin() { docker rm -fv $P >/dev/null 2>&1 || true; docker volume rm $V >/dev/null 2>&1 || true; }
trap fin EXIT
dit() { if [[ $2 == "$3" ]]; then echo "ok    $1 : $2"; else echo "ÉCHEC $1 : restauré « $2 », attendu « $3 »"; ko=1; fi; }
docker volume create $V >/dev/null
docker run --rm --hostname security-plane --network sauvegarde --cpus 1 --memory 768m --env-file secrets/restic.env -v sauvegarde-cache:/cache -v $V:/r \
  restic/restic:0.20.0 restore latest --tag security-plane --target /r --verify --quiet
lire() { docker run --rm --network none -v $V:/r:ro --entrypoint sh restic/restic:0.20.0 -c "$1"; }

# Authentik : vraie base, tables comparées à celle en marche
docker run -d --name $P --network none --memory 512m -e POSTGRES_HOST_AUTH_METHOD=trust -v $V:/r:ro postgres:16-alpine >/dev/null
for _ in $(seq 30); do docker exec $P pg_isready -q -h 127.0.0.1 && break; sleep 1; done
docker exec $P createdb -U postgres essai
docker exec $P pg_restore -U postgres -d essai --no-owner --no-acl --exit-on-error /r/s/exports/authentik.dump
for t in authentik_core_user authentik_core_group authentik_core_application authentik_flows_flow authentik_crypto_certificatekeypair; do
  q="select count(*) from $t"
  dit "Authentik $t" "$(docker exec $P psql -U postgres -d essai -Atc "$q")" "$(docker exec authentik-db sh -c "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -Atc '$q'")"
done

# Ziti : base lue par l'outil d'OpenZiti ; certificats identiques à ceux en service
I=$(docker inspect -f '{{.Image}}' ziti-controller1)
echo "      base Ziti, version $(docker run --rm --network none --user 0 -v $V:/r --entrypoint ziti "$I" ops db get-db-version /r/s/exports/ziti-ctrl.db 2>&1 | tail -1)"
docker run --rm --network none --user 0 -v $V:/r --entrypoint ziti "$I" ops db du /r/s/exports/ziti-ctrl.db 2>&1 | grep -aiE 'identities|services|routers' | head -6 || true
E='cd "$0" && find . -type f ! -path "./raft/*" ! -name "*.gzip" ! -name endpoints.yml -exec sha256sum {} + | sort -k2 | sha256sum | cut -c1-16'
for c in ziti-controller:company_brain_ziti-controller1 ziti-routeur:company_brain_ziti-router1; do
  dit "fichiers ${c%%:*}" "$(docker run --rm --network none -v $V:/r:ro --entrypoint sh restic/restic:0.20.0 -c "$E" "/r/s/${c%%:*}")" \
    "$(docker run --rm --network none -v "${c#*:}":/v:ro --entrypoint sh restic/restic:0.20.0 -c "$E" /v)"
done

# BunkerWeb, HAProxy, fichiers de lancement
dit "base BunkerWeb" "$(docker run --rm --network none --user 0 -v $V:/r --entrypoint python3 "$(docker inspect -f '{{.Image}}' bunkerweb-aio)" -c \
  "import sqlite3; print(sqlite3.connect('/r/s/exports/bunkerweb.sqlite3').execute('pragma integrity_check').fetchone()[0])")" ok
dit "haproxy.cfg" "$(lire 'sha256sum < /r/s/haproxy/haproxy.cfg')" "$(sudo -n sha256sum < /etc/haproxy/haproxy.cfg)"
dit "docker-compose.yml" "$(lire 'sha256sum < /r/s/compose/docker-compose.yml')" "$(sha256sum < /opt/docker/company_brain/docker-compose.yml)"
dit ".env" "$(lire 'sha256sum < /r/s/compose/.env' | cut -c1-12)" "$(sha256sum < /opt/docker/company_brain/.env | cut -c1-12)"
[[ $ko == 0 ]] && echo "RESTAURATION BONNE" || { echo "RESTAURATION À REVOIR"; exit 1; }
