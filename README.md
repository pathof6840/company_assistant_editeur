# company_assistant_editeur

Modules de l'éditeur pour son instance company_assistant (**ca-manager**), jamais livrés aux clients.

Premier module : **Flotte** (console centrale, `docs/console.md` du cœur, étape 3) : rapports des serveurs clients,
abonnements et paquets, file d'ordres signés. Le client vient chercher ses ordres ; la clé de l'éditeur reste hors
ligne (`scripts/editeur.py` du cœur).

Installation sur ca-manager : paquet Python ajouté à l'image de l'app (`docker-compose.override.yml` de ca-manager),
plugin activé par son nom pointé dans `CA_PLUGINS` (`company_assistant_editeur.flotte`).

Documentation et commentaires en français ; mêmes règles que le cœur (CLAUDE.md du cœur).

## Sur ca-manager

1. `cp docker-compose.override.exemple.yml ../company_assistant/docker-compose.override.yml`
2. `./scripts/migrer.sh` (schéma `editeur`)
3. Dans `../company_assistant` : `docker compose up -d --no-deps app`

Tests : `./scripts/tests.sh` (lanceur du cœur, base jetable, SQL de `sql/` appliqué).
