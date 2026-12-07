# Politique « flotte », ajoutée au rôle de l'API (portal) sur ca-manager seulement (scripts/openbao-flotte.sh).
# Clé d'exploitation de la Flotte (07/12/2026, option b) : l'app la fait SIGNER, rien d'autre (ni export, ni
# rotation, ni configuration : chemins exacts, pas de glob). Les serveurs ne l'acceptent que pour sauvegarde et
# redémarrage (OPERATIONS_ACTIONS du contrat du cœur).
path "ca-transit/sign/flotte-exploitation" {
  capabilities = ["update"]
}
path "ca-transit/keys/flotte-exploitation" {
  capabilities = ["read"]
}
