#!/usr/bin/env bash
# Première installation sur le serveur de dépôt ; relancé, ne change ni les clés ni les données.
set -euo pipefail
cd "$(dirname "$0")"; umask 077
mkdir -p secrets/ziti iam donnees/objets donnees/versions etat
[[ -s secrets/racine.env ]] || printf 'ROOT_ACCESS_KEY=racine\nROOT_SECRET_KEY=%s\n' "$(openssl rand -hex 32)" > secrets/racine.env
docker run --rm --user 0 -v "$PWD:/d" --entrypoint sh python:3.13-slim -c 'chown -R 10020:10020 /d/iam /d/donnees /d/etat && chmod 700 /d/iam /d/donnees && chmod 755 /d/etat'
docker compose build -q gardien
docker compose up -d s3 gardien
