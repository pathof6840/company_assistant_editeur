#!/usr/bin/env bash
# Clé d'exploitation de la Flotte, sur ca-manager seulement (décision de l'éditeur du 07/12/2026, option b) :
# - crée la clé Ed25519 NON EXPORTABLE `flotte-exploitation` dans le moteur transit (ca-transit) d'OpenBao ;
# - écrit la politique `flotte` (signer avec cette clé, lire sa clé publique) et l'ajoute au rôle de l'API (portal) ;
# - affiche la clé PUBLIQUE, à inscrire dans OPERATIONS_PUBLIC_KEYS du contrat du cœur (gestion/contrat.py).
# Jeton racine temporaire obtenu avec la CLÉ DE RÉCUPÉRATION (saisie masquée), révoqué à la fin. Rejouable.
# Rotation : `bao write -f ca-transit/keys/flotte-exploitation/rotate`, ajouter la nouvelle clé publique au contrat,
# livrer la mise à jour à toute la flotte, puis seulement retirer l'ancienne.
set -euo pipefail
ici=$(cd "$(dirname "$0")/.." && pwd)
coeur=${CA_COEUR:-$(dirname "$ici")/company_assistant}
cd "$coeur"
[[ -f secrets/openbao/.initialise ]] || { echo "OpenBao n'est pas initialisé (cœur)" >&2; exit 1; }

bao() { docker compose exec -T -e BAO_ADDR=http://127.0.0.1:8200 -e BAO_TOKEN openbao bao "$@"; }
json() { python3 -Ic "import json,sys; d=json.load(sys.stdin); print($1)"; }
export BAO_TOKEN=""

bao operator generate-root -cancel >/dev/null 2>&1 || true
otp=$(bao operator generate-root -generate-otp)
nonce=$(bao operator generate-root -init -otp="$otp" -format=json | json 'd["nonce"]')
read -rsp "Clé de récupération OpenBao : " recovery; echo
encoded=$(printf %s "$recovery" | bao operator generate-root -nonce="$nonce" -format=json - | json 'd["encoded_token"]')
unset recovery
[[ -n "$encoded" ]] || { echo "Clé refusée." >&2; bao operator generate-root -cancel >/dev/null; exit 1; }
BAO_TOKEN=$(bao operator generate-root -decode="$encoded" -otp="$otp")
unset encoded otp
trap 'bao token revoke -self >/dev/null 2>&1 || true' EXIT

if ! bao read ca-transit/keys/flotte-exploitation >/dev/null 2>&1; then
  bao write -f ca-transit/keys/flotte-exploitation type=ed25519 exportable=false >/dev/null
  echo "Clé flotte-exploitation créée (ca-transit, non exportable)."
fi
bao policy write flotte - < "$ici/infra/openbao/policy-flotte.hcl" >/dev/null
politiques=$(bao read -format=json auth/approle/role/portal | json '",".join(sorted(set(d["data"]["token_policies"]) | {"flotte"}))')
bao write auth/approle/role/portal token_policies="$politiques" >/dev/null
echo "Politiques du rôle portal : $politiques"
echo "Clé publique (OPERATIONS_PUBLIC_KEYS) :"
bao read -format=json ca-transit/keys/flotte-exploitation \
  | json '"\n".join("  v" + v + " : " + k["public_key"] for v, k in sorted(d["data"]["keys"].items(), key=lambda kv: int(kv[0])))'
echo "Relancer l'app (docker compose up -d --no-deps app) : son jeton OpenBao actuel n'a pas encore la politique."
