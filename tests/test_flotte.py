"""Flotte (étape 1) : réception par le seul tunnel, contrat et signature du cœur, inscription sans recopier de clé,
clé différente refusée, état d'un serveur calculé de son dernier rapport."""

import base64
import os
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from company_assistant.core.config import Settings
from company_assistant.core.context import open_context
from company_assistant.core.resources import Context
from company_assistant.gestion.contrat import Envoi, EnvoiResultats, Rapport, Resultat, sign
from company_assistant.main import create_app
from company_assistant_editeur import flotte

DB = os.environ.get("CA_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DB, reason="CA_TEST_DATABASE_URL absent")
TUNNEL = "172.30.252.40"
SERVEUR = "ca.client.example.eu"


def publique(cle: Ed25519PrivateKey) -> str:
    return base64.b64encode(cle.public_key().public_bytes(serialization.Encoding.Raw,
                                                          serialization.PublicFormat.Raw)).decode()


def rapport(**kw) -> dict:
    now = datetime.now(UTC)
    return {
        "server": SERVEUR, "generated_at": now.isoformat(), "version": "v0.3.0",
        "components": [{"key": "postgres", "state": "ok"}, {"key": "bifrost", "state": "ok"}],
        "backup": {"state": "ok", "last_success": (now - timedelta(hours=2)).isoformat()},
        "subscription": {"state": "ok", "valid_until": "2027-11-30", "subscribed": ["a"], "active": ["a"]},
    } | kw


def envoi(cle, quand=None, **kw) -> dict:
    e = Envoi(server=SERVEUR, sent_at=quand or datetime.now(UTC), report=Rapport.model_validate(rapport(**kw)))
    return sign(e, cle).model_dump()


@pytest.fixture
async def env(monkeypatch):
    monkeypatch.setenv("FLOTTE_TUNNEL_IP", TUNNEL)
    settings = Settings(database_url=DB, plugins=["health", "company_assistant_editeur.flotte"], run_agents=False)
    app = create_app(settings, with_mcp=False)
    async with open_context(settings) as ctx:
        for t in ("rapports", "resultats", "demandes", "cles", "ordres"):
            await ctx.conn.execute(f"TRUNCATE editeur.{t}")
        await ctx.conn.execute("DELETE FROM ca.resources WHERE kind = %s", (flotte.KIND,))

        class E:
            pass

        e = E()
        e.settings, e.conn = settings, ctx.conn
        e.http = lambda hote=TUNNEL: httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=(hote, 4321)), base_url="http://console")
        e.ctx = Context(settings=settings, conn=ctx.conn, secrets=None, http=None)
        yield e


async def test_hors_du_tunnel_la_route_n_existe_pas(env):
    async with env.http("10.0.0.9") as c:
        r = await c.post("/api/flotte/v1/rapports", json=envoi(Ed25519PrivateKey.generate()))
    assert r.status_code == 404


async def test_inscription_puis_rapports(env):
    cle = Ed25519PrivateKey.generate()
    async with env.http() as c:
        # Inconnu, sans clé annoncée : refusé, rien d'enregistré
        r = await c.post("/api/flotte/v1/rapports", json=envoi(cle))
        assert r.status_code == 403
        # Clé annoncée et bonne signature : demande d'inscription, toujours 403 (aucun ordre)
        r = await c.post("/api/flotte/v1/rapports", json=envoi(cle), headers={"X-Cle-Serveur": publique(cle)})
        assert r.status_code == 403 and "inscription" in r.json()["message"]
        # Clé annoncée mais signature d'une autre clé : refusé
        autre = Ed25519PrivateKey.generate()
        r = await c.post("/api/flotte/v1/rapports", json=envoi(autre), headers={"X-Cle-Serveur": publique(cle)})
        assert r.status_code == 401
    demandes = await flotte._demandes(env.ctx)
    assert demandes[SERVEUR]["cle_publique"] == publique(cle) and demandes[SERVEUR]["envois"] == 1
    # Le portail propose la demande ; l'inscription reprend SA clé
    schema = await flotte._schema(env.ctx, {"properties": {"name": {}}})
    assert schema["properties"]["name"]["enum"] == [SERVEUR]
    s = flotte.Serveur(name=SERVEUR, client="Fiduciaire X")
    await flotte._check(env.ctx, s)
    await flotte._saved(env.ctx, None, s, "editeur:alice")
    assert await flotte._cle_du_serveur(env.conn, SERVEUR) == publique(cle)
    assert await flotte._demandes(env.ctx) == {}
    async with env.http() as c:
        r = await c.post("/api/flotte/v1/rapports", json=envoi(cle))
        assert r.status_code == 200 and r.json() == {"ordres": []}
        # Rapport rejoué ou daté hors délai : refusé
        r = await c.post("/api/flotte/v1/rapports", json=envoi(cle, quand=datetime.now(UTC) - timedelta(hours=1)))
        assert r.status_code == 422
        # Serveur réinstallé (autre clé) : refusé, signalé sur la fiche, jamais accepté d'office
        nouvelle = Ed25519PrivateKey.generate()
        r = await c.post("/api/flotte/v1/rapports", json=envoi(nouvelle), headers={"X-Cle-Serveur": publique(nouvelle)})
        assert r.status_code == 403
    assert await flotte._cle_du_serveur(env.conn, SERVEUR) == publique(cle)
    statut = await flotte._apply(env.ctx, s, [])
    assert statut["state"] == "error" and "AUTRE clé" in statut["detail"]


async def test_hors_contrat_refuse(env):
    cle = Ed25519PrivateKey.generate()
    await env.conn.execute("INSERT INTO editeur.cles (serveur, cle_publique, inscrit_par) VALUES (%s, %s, 't')",
                           (SERVEUR, publique(cle)))
    corps = envoi(cle)
    corps["payload"]["report"]["detail"] = "texte libre"   # champ hors contrat (contenu)
    async with env.http() as c:
        r = await c.post("/api/flotte/v1/rapports", json=corps)
    assert r.status_code == 422
    assert (await (await env.conn.execute("SELECT count(*) AS n FROM editeur.rapports")).fetchone())["n"] == 0


async def test_resultats_des_ordres(env):
    cle = Ed25519PrivateKey.generate()
    await env.conn.execute("INSERT INTO editeur.cles (serveur, cle_publique, inscrit_par) VALUES (%s, %s, 't')",
                           (SERVEUR, publique(cle)))
    now = datetime.now(UTC)
    res = Resultat(id="ordre-0001", type="sauvegarde", status="ok", detail="Sauvegarde demandée", finished_at=now)
    async with env.http() as c:
        r = await c.post("/api/flotte/v1/resultats",
                         json=sign(EnvoiResultats(server=SERVEUR, sent_at=now, results=[res]), cle).model_dump())
    assert r.status_code == 200 and r.json() == {"recus": 1}


async def test_etat_mis_a_jour_a_chaque_rapport(env):
    """L'état affiché au portail suit les rapports (et la veille), pas seulement l'enregistrement de la fiche."""
    from psycopg.types.json import Jsonb

    cle = Ed25519PrivateKey.generate()
    await env.conn.execute("INSERT INTO editeur.cles (serveur, cle_publique, inscrit_par) VALUES (%s, %s, 't')",
                           (SERVEUR, publique(cle)))
    await env.conn.execute(
        "INSERT INTO ca.resources (kind, name, definition, owner, status) VALUES (%s, %s, %s, 'user:t', %s)",
        (flotte.KIND, SERVEUR, Jsonb({"name": SERVEUR, "client": "X"}),
         Jsonb({"state": "error", "detail": "Aucun rapport reçu depuis l'inscription"})))
    async with env.http() as c:
        assert (await c.post("/api/flotte/v1/rapports", json=envoi(cle))).status_code == 200
    statut = (await (await env.conn.execute("SELECT status FROM ca.resources WHERE kind = %s AND name = %s",
                                            (flotte.KIND, SERVEUR))).fetchone())["status"]
    assert statut["state"] == "ok"
    assert await flotte.rafraichir(env.conn) == 1


def test_etat_d_un_serveur():
    now = datetime.now(UTC)
    ok = flotte.etat(rapport(), now - timedelta(minutes=3), False, now)
    assert ok["state"] == "ok" and "version v0.3.0" in ok["detail"]
    assert flotte.etat(rapport(), now - timedelta(hours=2), False, now)["state"] == "error"
    panne = flotte.etat(rapport(components=[{"key": "bifrost", "state": "error"}]), now, False, now)
    assert panne["state"] == "error" and "bifrost" in panne["detail"]
    vieille = rapport(backup={"state": "ok", "last_success": (now - timedelta(days=3)).isoformat()})
    assert flotte.etat(vieille, now, False, now)["state"] == "warning"
    renouveler = rapport(subscription={"state": "warning", "valid_until": "2026-12-20", "subscribed": [], "active": []})
    assert "à renouveler" in flotte.etat(renouveler, now, False, now)["detail"]
    assert flotte.etat(None, None, False, now)["state"] == "error"
