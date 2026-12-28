#!/usr/bin/env bash
# Usage : ./relier-ziti.sh JETON.jwt   (tunnel SERVEUR « depot-sauvegarde » créé au portail du cœur, jeton valable 24 h)
set -euo pipefail
cd "$(dirname "$0")"; umask 077
jeton=$(realpath "${1:?Usage : $0 JETON.jwt}"); [[ -s $jeton ]] || { echo "Jeton introuvable ou vide." >&2; exit 1; }
[[ ! -e secrets/ziti/depot.json ]] || { echo "Déjà enrôlé : rien n'est écrasé." >&2; exit 1; }
image=openziti/ziti-tunnel:2.0.8
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/secrets/ziti:/id" -v "$jeton:/jeton.jwt:ro" --entrypoint ziti "$image" \
  edge enroll --jwt /jeton.jwt --out /id/depot.json >/dev/null
docker run --rm --user 0 -v "$PWD/secrets/ziti:/id" --entrypoint sh "$image" -c "chown 10001:0 /id/depot.json && chmod 600 /id/depot.json && chmod 711 /id"
rm -f "$jeton"
docker compose --profile ziti up -d --no-deps ziti
echo "Tunnel démarré, jeton supprimé : le portail doit le montrer « connecté »."
