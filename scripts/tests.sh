#!/usr/bin/env bash
# Tests du dépôt de l'éditeur avec le lanceur du cœur (base jetable, même image) : le SQL de sql/ est appliqué, le
# code et les tests de ce dépôt sont montés sur /x. Cœur attendu à côté (CA_COEUR, par défaut ../company_assistant).
set -euo pipefail
ici=$(cd "$(dirname "$0")/.." && pwd)
coeur=${CA_COEUR:-$(dirname "$ici")/company_assistant}
CA_TESTS_EXTRA=$ici exec "$coeur/scripts/tests.sh" -c /w/app/pyproject.toml -p conftest /x/tests "$@"
