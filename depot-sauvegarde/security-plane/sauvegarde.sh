#!/usr/bin/env bash
# Sauvegarde du security plane vers le dépôt immuable (un envoi par heure). Rien n'est arrêté ni redémarré.
# Cron le lance toutes les 15 min : il ne fait rien si la dernière réussite a moins de 55 min, donc un échec est réessayé 15 min plus tard.
#   ./sauvegarde.sh            exporter et envoyer, si l'heure est venue
#   ./sauvegarde.sh --maintenant  sans attendre l'heure
#   ./sauvegarde.sh --a-blanc  exporter, vérifier et lister, sans rien envoyer
set -Eeuo pipefail
cd "$(dirname "$0")"; umask 077
exec 9>verrou; flock -n 9 || { echo "Un passage est déjà en cours."; exit 0; }
blanc=; [[ ${1:-} == --a-blanc ]] && blanc=1
if [[ -z ${1:-} ]]; then   # état absent, illisible, en échec ou daté du futur : on envoie
  age=$(jq -r 'select(.reussi==true) | (now - (.debut|fromdateiso8601)) | floor' etat.json 2>/dev/null || true)
  if [[ $age =~ ^[0-9]+$ ]] && (( age < ${INTERVALLE_MIN:-55} * 60 )); then echo "Dernière réussite il y a $((age / 60)) min : rien à faire."; exit 0; fi
fi
debut=$(date -u +%FT%TZ); etape=depart; E=exports; rm -rf "$E"; mkdir -p "$E"
instantane_ziti=/tmp/sauvegarde-ctrl.db
menage() { docker exec ziti-controller1 rm -f "$instantane_ziti" 2>/dev/null || true; docker exec bunkerweb-aio rm -f /tmp/sauvegarde-bw.sqlite3 2>/dev/null || true; rm -rf "$E"; }
etat() { [[ -n $blanc ]] && return; local ok=$1 fin; fin=$(date -u +%FT%TZ)
  # Jamais recréé à chaque passage : l'agent de supervision le relirait en entier. 5 Mo (plus d'un an) : un ancien fichier gardé.
  [[ $(stat -c %s historique.jsonl 2>/dev/null || echo 0) -le ${HISTORIQUE_MAX:-5000000} ]] || mv historique.jsonl historique.jsonl.1
  jq -cn --arg d "$debut" --arg f "$fin" --argjson ok "$ok" --arg e "$etape" --argjson a "${ajoute:-0}" \
    '{debut:$d,fin:$f,reussi:$ok,etape_en_echec:(if $ok then null else $e end),octets_ajoutes:$a}' | tee -a historique.jsonl > etat.json.tmp
  mv etat.json.tmp etat.json; }
trap 'etat false; menage; echo "ÉCHEC à l’étape $etape" >&2' ERR

etape=authentik
docker exec authentik-db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -Z0' > "$E/authentik.dump"
docker exec -i authentik-db pg_restore -l < "$E/authentik.dump" > "$E/authentik.liste"   # fichier : « grep -q » couperait le tube
grep -q 'TABLE DATA public authentik_core_user ' "$E/authentik.liste"

etape=ziti    # copie cohérente faite par le contrôleur lui-même, pendant qu'il tourne
copie_ziti() { docker exec ziti-controller1 ziti agent controller snapshot-db "$instantane_ziti" >/dev/null 2>&1; }
copie_ziti || { sleep 62; copie_ziti; }   # le contrôleur refuse plus d'une copie par minute
docker cp -q ziti-controller1:"$instantane_ziti" "$E/ziti-ctrl.db"; [[ $(stat -c %s "$E/ziti-ctrl.db") -gt 100000 ]]

etape=bunkerweb
docker exec bunkerweb-aio python3 -c "
import sqlite3
s=sqlite3.connect('file:/data/lib/db.sqlite3?mode=ro',uri=True); d=sqlite3.connect('/tmp/sauvegarde-bw.sqlite3'); s.backup(d)
assert d.execute('pragma integrity_check').fetchone()[0]=='ok'"
docker cp -q bunkerweb-aio:/tmp/sauvegarde-bw.sqlite3 "$E/bunkerweb.sqlite3"

etape=liste
docker inspect -f '{{.Name}} {{.Config.Image}} {{.Image}}' $(docker ps -aq) > "$E/conteneurs.txt"; dpkg-query -W > "$E/paquets.txt"
V=company_brain
M=(-v "$PWD/$E:/s/exports:ro" -v "${V}_ziti-controller1:/s/ziti-controller:ro" -v "${V}_ziti-router1:/s/ziti-routeur:ro" -v "${V}_bw-storage:/s/bunkerweb:ro"
   -v "${V}_authentik_media:/s/authentik-media:ro" -v /opt/docker/company_brain:/s/compose:ro -v /etc/haproxy:/s/haproxy:ro
   -v /opt/openziti/etc/identities:/s/tunnel-hote:ro -v /etc/secureshield:/s/secureshield:ro -v /etc/netplan:/s/netplan:ro)
restic() { nice docker run --rm -i --hostname security-plane --network sauvegarde --cpus 1 --memory 768m --env-file secrets/restic.env -v sauvegarde-cache:/cache "${M[@]}" restic/restic:0.20.0 "$@"; }
if [[ -n $blanc ]]; then
  docker run --rm --network none "${M[@]}" --entrypoint sh restic/restic:0.20.0 -c 'du -sh /s/*; du -sh /s; ls -la /s/exports'
  menage; echo "Essai à blanc réussi : rien envoyé."; exit 0
fi

etape=envoi
restic cat config >/dev/null 2>&1 || restic init >/dev/null
resume=$(restic backup --json --quiet --tag security-plane --exclude /s/ziti-controller/raft --exclude /s/bunkerweb/lib/db.sqlite3 --exclude '/s/bunkerweb/cache/jinja_cache' /s | jq -c 'select(.message_type=="summary")' | tail -1)
ajoute=$(jq '.data_added_packed // .data_added' <<<"$resume"); [[ -n $ajoute ]]
if [[ $(cat retention 2>/dev/null) != $(date -u +%F) ]]; then
  etape=retention; restic forget --quiet --tag security-plane --group-by tags --keep-hourly 24 --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --prune >/dev/null
  date -u +%F > retention
fi
if [[ $(cat controle 2>/dev/null) != $(date -u +%G-%V) ]]; then
  etape=controle; restic check --quiet --read-data-subset=5% >/dev/null; date -u +%G-%V > controle
fi
etat true; menage
