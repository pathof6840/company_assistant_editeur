# Dépôt de sauvegarde immuable des serveurs de l'éditeur

Installé le 28/12/2026 sur `secope01` (nœud 003), `/opt/docker/depot-sauvegarde`. Pour NOS serveurs seulement : chez un client, le S3 du
client (`docs/sauvegardes.md` du cœur).

- **S3 versitygw 1.12.0** (Apache 2.0), un bucket et une clé limitée par serveur. Verrou COMPLIANCE de **35 jours** posé à l'écriture.
- **Le serveur** ajoute, relit et pose des marques d'effacement (restic en a besoin). Il ne peut ni effacer une version, ni toucher au verrou, ni voir
  les autres serveurs. Clé volée : tout semble effacé, tout se rétablit en retirant les marques.
- **Gardien** (toutes les 6 h, `etat/etat.json`) : prolonge les verrous des objets encore utilisés, donc tout objet effacé reste récupérable
  **30 jours au moins** ; purge les versions effacées au verrou expiré ; signale effacement massif, disparition des instantanés, objet récrit,
  sauvegarde muette (3 h), disque (80 %). En cas d'attaque possible, il ne purge plus : `touch etat/reprendre-<serveur>` après vérification.
- **Aucune clé de déchiffrement ici** : restic chiffre, déduplique et compresse (`RESTIC_COMPRESSION=max`) sur chaque serveur.
  Le S3 ne peut faire ni l'un ni l'autre sur des données chiffrées.
- **Limites** : root sur ce serveur, ou le compte OVH, peuvent tout effacer. Prévoir une seconde copie hors d'OVH.

| Script | Rôle |
|---|---|
| `installer.sh` | première installation ; relançable |
| `ajouter-serveur.sh NOM` | bucket, compte limité, clé dans `secrets/serveurs/NOM.env` |
| `relier-ziti.sh JETON.jwt` | tunnel serveur du réseau du client ; seul chemin depuis les autres serveurs |
| `essai.sh` | 24 vérifications dans une copie jetable, attaque comprise |

Reste à faire : raccorder les serveurs, essais de restauration, remontée des alertes de `etat.json`.
