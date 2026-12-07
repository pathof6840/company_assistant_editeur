#!/usr/bin/env bash
# Applique les migrations du dépôt de l'éditeur (sql/*.sql) à la base de ca-manager, avec l'outil du cœur (`migrer` :
# un nouveau fichier par changement, empreinte vérifiée, inscription dans ca.schema_migrations). Noms préfixés
# « editeur- » : jamais en collision avec ceux du cœur. Cœur attendu à côté (CA_COEUR).
set -euo pipefail
ici=$(cd "$(dirname "$0")/.." && pwd)
coeur=${CA_COEUR:-$(dirname "$ici")/company_assistant}
cd "$coeur"
conteneur=$(docker compose ps -q postgres)
docker compose exec -T postgres sh -c 'rm -rf /tmp/editeur-sql && mkdir /tmp/editeur-sql'
for f in "$ici"/sql/editeur-*.sql; do docker cp -q "$f" "$conteneur:/tmp/editeur-sql/"; done
docker compose exec -T -e MIGRATIONS_DIR=/tmp/editeur-sql postgres migrer
