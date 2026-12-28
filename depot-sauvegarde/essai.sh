#!/usr/bin/env bash
# Essai complet dans une copie jetable (autre dossier, autre projet, autre port) : ./essai.sh. Ne touche jamais au vrai dépôt.
set -euo pipefail
ici="$(cd "$(dirname "$0")" && pwd)"; D=$(mktemp -d); export COMPOSE_PROJECT_NAME=essai-depot DEPOT_PORT=18333
cp -r "$ici"/{docker-compose.yml,gardien,installer.sh,ajouter-serveur.sh,essai.py} "$D"; cd "$D"
fin() { docker compose down -v >/dev/null 2>&1; docker run --rm --user 0 -v "$D:/d" --entrypoint sh python:3.13-slim -c 'rm -rf /d/*' ; rm -rf "$D"; docker rmi -f essai-depot-gardien >/dev/null 2>&1 || true; }
trap fin EXIT
./installer.sh >/dev/null 2>&1; docker compose stop gardien >/dev/null 2>&1
./ajouter-serveur.sh serveur-a; ./ajouter-serveur.sh serveur-b
A=$(sed -n 's/^AWS_SECRET_ACCESS_KEY=//p' secrets/serveurs/serveur-a.env); B=$(sed -n 's/^AWS_SECRET_ACCESS_KEY=//p' secrets/serveurs/serveur-b.env)
docker compose run --rm -T --no-deps -v "$D/gardien:/g:ro" -e PYTHONPATH=/g -e TMPDIR=/etat --entrypoint python gardien /g/test_releve.py
docker compose run --rm -T -v "$D/essai.py:/essai.py:ro" -e CLE_A="$A" -e CLE_B="$B" --entrypoint python gardien /essai.py
