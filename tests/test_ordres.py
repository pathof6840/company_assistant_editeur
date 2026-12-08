"""Flotte, étape 3 : ordres signés par la clé d'exploitation (coffre), revérifiés avec les clés du contrat, remis au
relais avec la réponse au rapport jusqu'au résultat, retirés de la file à la suppression."""

import base64
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError

from company_assistant.gestion.contrat import Enveloppe, EnvoiResultats, Resultat, check_order, sign
from company_assistant.core.resources import Context
from company_assistant_editeur.flotte import ordres
from test_flotte import SERVEUR, env, envoi, publique  # noqa: F401 (fixture)

EXPLOITATION = Ed25519PrivateKey.generate()


class Coffre:
    """Moteur transit simulé : signe comme OpenBao (« vault:v1:<base64> »)."""

    def __init__(self, cle=EXPLOITATION):
        self.cle, self.appels = cle, []

    async def transit(self, chemin, corps):
        self.appels.append(chemin)
        signature = self.cle.sign(base64.b64decode(corps["input"]))
        return {"signature": "vault:v1:" + base64.b64encode(signature).decode()}


@pytest.fixture
async def flotte_env(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ordres, "cles_du_contrat", lambda: (publique(EXPLOITATION),))
    await env.conn.execute("TRUNCATE editeur.ordres")
    await env.conn.execute("DELETE FROM ca.resources WHERE kind = %s", (ordres.KIND,))
    env.cle = Ed25519PrivateKey.generate()
    await env.conn.execute("INSERT INTO editeur.cles (serveur, cle_publique, inscrit_par) VALUES (%s, %s, 't')",
                           (SERVEUR, publique(env.cle)))
    env.ctx = Context(settings=env.settings, conn=env.conn, secrets=Coffre(), http=None)
    return env


async def _creer(env, **kw) -> ordres.Ordre:
    o = ordres.Ordre(**({"name": "sauvegarde-test", "serveur": SERVEUR, "action": "sauvegarde"} | kw))
    await ordres._check(env.ctx, o)
    await ordres._saved(env.ctx, None, o, "user:editeur")
    return o


def test_pas_de_champ_service():
    # « service » est réservé par le portail au service de rattachement (droits, audit) : un ordre de sauvegarde
    # (service vide) échouait en 500 à l'audit (08/12/2026)
    assert "service" not in ordres.Ordre.model_fields


def test_formulaire():
    with pytest.raises(ValidationError):
        ordres.Ordre(name="r1-x", serveur=SERVEUR, action="redemarrer")               # service manquant
    with pytest.raises(ValidationError):
        ordres.Ordre(name="s1-x", serveur=SERVEUR, action="sauvegarde", a_redemarrer="app")
    with pytest.raises(ValidationError):
        ordres.Ordre(name="r2-x", serveur=SERVEUR, action="redemarrer", a_redemarrer="postgres")   # hors liste
    with pytest.raises(ValidationError):
        ordres.Ordre(name="m-x", serveur=SERVEUR, action="mise_a_jour")               # hors ligne seulement


async def test_ordre_signe_remis_puis_resultat(flotte_env):
    env = flotte_env
    o = await _creer(env)
    ligne = await (await env.conn.execute("SELECT * FROM editeur.ordres")).fetchone()
    assert ligne["signe_par"] == "exploitation" and ligne["serveur"] == SERVEUR
    # Le serveur l'accepterait (clé d'exploitation de son contrat) ; jamais avec la seule clé de l'éditeur
    enveloppe = Enveloppe.model_validate(ligne["enveloppe"])
    assert check_order(enveloppe, SERVEUR, datetime.now(UTC), operations_keys=(publique(EXPLOITATION),)).id == ligne["id"]
    with pytest.raises(ValueError):
        check_order(enveloppe, SERVEUR, datetime.now(UTC), operations_keys=())
    assert (await ordres._apply(env.ctx, o, []))["state"] == "waiting"

    async with env.http() as c:
        r = await c.post("/api/flotte/v1/rapports", json=envoi(env.cle))
        assert r.status_code == 200 and [e["payload"]["id"] for e in r.json()["ordres"]] == [ligne["id"]]
        assert "Relevé" in (await ordres._apply(env.ctx, o, []))["detail"]
        # Résultat reçu : l'ordre n'est plus remis
        res = Resultat(id=ligne["id"], type="sauvegarde", status="ok", detail="Sauvegarde demandée",
                       finished_at=datetime.now(UTC))
        corps = sign(EnvoiResultats(server=SERVEUR, sent_at=datetime.now(UTC), results=[res]), env.cle).model_dump()
        assert (await c.post("/api/flotte/v1/resultats", json=corps)).status_code == 200
        r = await c.post("/api/flotte/v1/rapports", json=envoi(env.cle))
        assert r.json() == {"ordres": []}
    assert await ordres._apply(env.ctx, o, []) == {"state": "ok", "label": "Fait", "detail": "Fait : Sauvegarde demandée"}


async def test_cle_du_coffre_absente_du_contrat(flotte_env):
    env = flotte_env
    env.ctx = Context(settings=env.settings, conn=env.conn, secrets=Coffre(Ed25519PrivateKey.generate()), http=None)
    with pytest.raises(ValueError, match="OPERATIONS_PUBLIC_KEYS"):
        await _creer(env)
    assert (await (await env.conn.execute("SELECT count(*) AS n FROM editeur.ordres")).fetchone())["n"] == 0


async def test_retire_de_la_file(flotte_env):
    env = flotte_env
    o = await _creer(env, name="redemarrage-bifrost", action="redemarrer", a_redemarrer="bifrost")
    await ordres._remove(env.ctx, o)
    async with env.http() as c:
        assert (await c.post("/api/flotte/v1/rapports", json=envoi(env.cle))).json() == {"ordres": []}
    assert (await ordres._apply(env.ctx, o, []))["state"] == "disabled"
    with pytest.raises(ValueError, match="Repère déjà pris"):
        await ordres._check(env.ctx, o)


async def test_serveur_non_inscrit(flotte_env):
    with pytest.raises(ValueError, match="non inscrit"):
        await ordres._check(flotte_env.ctx, ordres.Ordre(name="sauve-x", serveur="autre.example.eu", action="sauvegarde"))


def test_etat_d_un_ordre():
    now = datetime.now(UTC)
    base = {"annule_le": None, "remis_le": None, "expire_le": now + timedelta(hours=1), "type": "redemarrer"}
    assert ordres.etat_ordre(base, None, now)["state"] == "waiting"
    assert ordres.etat_ordre(base, None, now)["label"] == "En file"     # pas « À compléter » : rien à faire
    releve = ordres.etat_ordre(base | {"remis_le": now}, None, now)
    assert "fenêtre" in releve["detail"] and releve["label"] == "En cours"
    assert ordres.etat_ordre(base | {"expire_le": now - timedelta(minutes=1)}, None, now)["state"] == "error"
    refuse = ordres.etat_ordre(base, {"status": "refuse", "detail": "Ordre refusé : signature"}, now)
    assert refuse == {"state": "error", "label": "Refusé", "detail": "Refusé par le serveur : Ordre refusé : signature"}
    # Jamais « Opérationnel » pour un ordre exécuté : chaque état a son libellé
    assert ordres.etat_ordre(base, {"status": "ok", "detail": "Sauvegarde demandée"}, now)["label"] == "Fait"
