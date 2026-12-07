-- Module Flotte (ca-manager seulement) : rapports et résultats reçus des serveurs clients, demandes d'inscription.
-- Métadonnées seulement (contrat gestion/contrat.py du cœur) : jamais de contenu d'un client.
-- Les serveurs inscrits sont des ressources du portail (ca.resources, kind « flotte-serveur ») ; leur clé : editeur.cles.
SET client_min_messages = warning;
CREATE SCHEMA IF NOT EXISTS editeur;
GRANT USAGE ON SCHEMA editeur TO ca_app;

-- Rapports vérifiés (signature de la clé du serveur inscrit) ; 30 jours gardés, purge à la réception
CREATE TABLE IF NOT EXISTS editeur.rapports (
    serveur  text        NOT NULL,
    recu_le  timestamptz NOT NULL DEFAULT now(),
    envoye_le timestamptz NOT NULL,
    rapport  jsonb       NOT NULL,
    PRIMARY KEY (serveur, recu_le)
);
GRANT SELECT, INSERT, DELETE ON editeur.rapports TO ca_app;

-- Résultats des ordres, tels que signés par le serveur
CREATE TABLE IF NOT EXISTS editeur.resultats (
    serveur  text        NOT NULL,
    ordre    text        NOT NULL,
    recu_le  timestamptz NOT NULL DEFAULT now(),
    resultat jsonb       NOT NULL,
    PRIMARY KEY (serveur, ordre)
);
GRANT SELECT, INSERT, UPDATE, DELETE ON editeur.resultats TO ca_app;

-- Serveur pas encore inscrit qui a envoyé un rapport bien signé par SA clé : l'éditeur l'accepte au portail (choix
-- dans une liste, sans recopier de clé). Une demande ne donne aucun droit et n'est jamais répondue par des ordres.
CREATE TABLE IF NOT EXISTS editeur.demandes (
    serveur      text        PRIMARY KEY,
    cle_publique text        NOT NULL,
    premiere_le  timestamptz NOT NULL DEFAULT now(),
    derniere_le  timestamptz NOT NULL DEFAULT now(),
    envois       integer     NOT NULL DEFAULT 1
);
GRANT SELECT, INSERT, UPDATE, DELETE ON editeur.demandes TO ca_app;

-- Clé publique de chaque serveur inscrit, reprise de sa demande à l'inscription (jamais recopiée à la main).
-- Une autre clé plus tard (serveur réinstallé) : nouvelle demande, signalée sur la fiche, jamais acceptée d'office.
CREATE TABLE IF NOT EXISTS editeur.cles (
    serveur      text        PRIMARY KEY,
    cle_publique text        NOT NULL,
    inscrit_le   timestamptz NOT NULL DEFAULT now(),
    inscrit_par  text        NOT NULL
);
GRANT SELECT, INSERT, UPDATE, DELETE ON editeur.cles TO ca_app;
