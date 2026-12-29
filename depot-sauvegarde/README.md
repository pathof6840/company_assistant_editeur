# Dépôt de sauvegarde immuable des serveurs de l'éditeur

Installé le 28/12/2026 sur `secope01` (nœud 003), `/opt/docker/depot-sauvegarde`. Pour NOS serveurs seulement : chez un client, le S3 du
client (`docs/sauvegardes.md` du cœur).

- **S3 versitygw 1.12.0** (Apache 2.0), un bucket et une clé limitée par serveur. Verrou COMPLIANCE de **35 jours** posé à l'écriture.
- **Le serveur** ajoute, relit et pose des marques d'effacement (restic en a besoin). Il ne peut ni effacer une version, ni toucher au verrou, ni voir
  les autres serveurs. Clé volée : tout semble effacé, tout se rétablit en retirant les marques.
- **Gardien** (entretien toutes les 6 h, contrôle et relevé toutes les heures, `etat/etat.json`) : prolonge les verrous des objets encore utilisés, donc tout objet effacé reste récupérable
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

## Relevé (`etat/releve.jsonl`)

Pour le menu « Sauvegardes » de SecureShield (D.130). Une ligne JSON par fait, `schema` = `depot-sauvegarde/1`, heures UTC, octets chiffrés tels
que reçus. Dates, tailles et nombres seulement : ni noms d'objets, ni contenu, ni clé. Verrous de restic et dossiers `essai-*` exclus.
Au-delà de 5 Mo, l'ancien fichier devient `releve.jsonl.1`.

| `type` | Quand | Champs, en plus de `schema` et `le` |
|---|---|---|
| `depot` | chaque heure | `reussi`, `alertes`, `octets_total`, `octets_libres`, `octets_par_jour`, `jours_avant_plein` |
| `serveur` | chaque heure, un par serveur | `serveur`, `lu`, `alertes`, `octets_gardes`, `dernier_instantane`, `plus_ancien_instantane`, `instantanes_gardes`, `octets_recus_24h`, `instantanes_recus_24h` |
| `jour` | une fois par serveur et par jour terminé | `serveur`, `jour`, `premier_jour`, `instantanes_recus`, `octets_recus`, `objets_effaces`, `plus_long_silence_min` |

- `lu` faux : bucket illisible, aucun chiffre ; `le` ancien : gardien arrêté. Dans les deux cas : « inconnu », jamais l'ancienne couleur.
- `octets_gardes` compte tout ce qui est courant dans le bucket, dossiers d'essai compris.
- `octets_par_jour` : moyenne des 7 derniers jours entiers, premier jour de chaque serveur exclu ; `null` tant qu'aucun jour ne compte.
- `jours_avant_plein` : `null` si non calculable **ou** supérieur à 35 jours (les anciens objets commencent alors à libérer de la place).
- `alertes` : `disque`, `effacement_massif`, `aucun_instantane`, `objets_recrits`, `sauvegarde_muette` (3 h), `gardien_en_echec`.
- `effacement_massif` : plus d'octets effacés en 24 h que d'octets gardés. Reste affichée, purge arrêtée, jusqu'à `etat/reprendre-<serveur>` (pris en compte à
  l'entretien suivant, 6 h au plus) ; créé moins de 24 h après l'effacement, il peut laisser l'alerte se relever.
- Un paquet repris d'un jour sur l'autre ne compte que le jour de son arrivée.
