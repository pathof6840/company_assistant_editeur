-- Module Flotte, étape 3 : file d'ordres par serveur (07/12/2026).
-- Un ordre est mis en file déjà SIGNÉ (enveloppe du contrat du cœur) : la Flotte ne fait que le remettre au relais du
-- serveur avec la réponse à son rapport, jusqu'à ce que le résultat arrive ou que l'ordre expire.
-- Signé par la clé d'exploitation (OpenBao transit, sauvegarde et redémarrage seulement) ou, plus tard, par la clé hors
-- ligne de l'éditeur (abonnement, paquet, mise à jour : étape 2).
CREATE TABLE IF NOT EXISTS editeur.ordres (
    id        text        PRIMARY KEY,                 -- identifiant de l'ordre (contrat : [A-Za-z0-9-]{8,64})
    repere    text        NOT NULL UNIQUE,             -- nom de la fiche au portail
    serveur   text        NOT NULL,
    type      text        NOT NULL,
    enveloppe jsonb       NOT NULL,
    signe_par text        NOT NULL,                    -- « exploitation » ou « editeur »
    emis_le   timestamptz NOT NULL,
    expire_le timestamptz NOT NULL,
    emis_par  text        NOT NULL,
    remis_le  timestamptz,                             -- dernière remise au relais
    remises   integer     NOT NULL DEFAULT 0,
    annule_le timestamptz                              -- retiré de la file (un ordre déjà relevé s'exécute quand même)
);
CREATE INDEX IF NOT EXISTS ordres_serveur ON editeur.ordres (serveur, expire_le);
GRANT SELECT, INSERT, UPDATE ON editeur.ordres TO ca_app;
