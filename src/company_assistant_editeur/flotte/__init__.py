"""Flotte : la console centrale de l'éditeur, sur ca-manager seulement (docs/console.md du cœur, étape 3).

Étape 1 (lecture) :
- **Réception** (`POST /api/flotte/v1/rapports`, `POST /api/flotte/v1/resultats`) : appelée par le relais de chaque
  serveur client, par le réseau Ziti de l'éditeur ; acceptée du seul tunnel qui héberge le service (FLOTTE_TUNNEL_IP),
  404 partout ailleurs. Chaque envoi est vérifié : contrat du cœur (gestion/contrat.py), signature par la clé du
  serveur, date d'envoi récente. Un serveur inconnu dont l'envoi est bien signé par SA clé devient une **demande
  d'inscription** : il ne reçoit rien et l'éditeur l'accepte au portail en la choisissant dans une liste (aucune clé à
  recopier). Une clé différente de celle inscrite est refusée et signalée sur la fiche.
- **Serveurs** : ressource du portail « Serveur client » (le portail du cœur en fait la page, la fiche et l'état,
  sans code d'interface livré aux clients) ; état calculé à partir du dernier rapport.

Étape 3 (ordres, `ordres.py`) : la réponse au rapport porte les ordres en attente pour ce serveur (signés par la clé
d'exploitation pour sauvegarde et redémarrage ; par la clé hors ligne de l'éditeur pour le reste, étape 2).
Métadonnées seulement : le contrat du cœur borne ce qu'un serveur peut envoyer ; rien d'autre n'est accepté.
"""

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from company_assistant.core.config import Settings, get_settings
from company_assistant.core.context import open_context
from company_assistant.core.erreurs import ErreurApi
from company_assistant.core.plugins import Plugin
from company_assistant.core.resources import Context, Resource
from company_assistant.gestion.contrat import Enveloppe, Envoi, EnvoiResultats, ReponseConsole, verify
from company_assistant_editeur.flotte import ordres as file_ordres

log = logging.getLogger(__name__)
router = APIRouter()

KIND = "flotte-serveur"
DECALAGE = timedelta(minutes=10)      # horloges des serveurs ; un envoi plus vieux ou daté du futur est refusé
CONSERVATION = timedelta(days=30)
TAILLE_MAX = 1_000_000
RAPPORT_ABSENT = timedelta(minutes=30)
SAUVEGARDE_ANCIENNE = timedelta(hours=36)
HOTE = r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$"


# ---------------------------------------------------------------- Réception
def _tunnel_ip() -> str:
    return os.environ.get("FLOTTE_TUNNEL_IP", "")


async def envoi_verifie(request: Request) -> tuple[Enveloppe, dict]:
    """Corps borné, enveloppe du contrat ; 404 hors du tunnel (la route n'existe pas ailleurs)."""
    hote = request.client.host if request.client else ""
    if not _tunnel_ip() or hote != _tunnel_ip():
        raise ErreurApi(404, "introuvable", "Introuvable")
    corps = await request.body()
    if len(corps) > TAILLE_MAX:
        raise ErreurApi(413, "saisie_invalide", "Envoi trop gros")
    try:
        enveloppe = Enveloppe.model_validate_json(corps)
    except ValidationError:
        raise ErreurApi(422, "saisie_invalide", "Envoi hors contrat") from None
    return enveloppe, enveloppe.payload


async def _cle_du_serveur(conn, serveur: str) -> str | None:
    ligne = await (await conn.execute("SELECT cle_publique FROM editeur.cles WHERE serveur = %s", (serveur,))).fetchone()
    return ligne["cle_publique"] if ligne else None


async def _authentifier(conn, enveloppe: Enveloppe, serveur: str, cle_annoncee: str | None) -> bool:
    """True si l'envoi est signé par la clé INSCRITE du serveur. Sinon : demande d'inscription (clé annoncée, bien
    signée) ou refus ; jamais d'ordre pour un serveur non inscrit."""
    inscrite = await _cle_du_serveur(conn, serveur)
    if inscrite:
        try:
            verify(enveloppe, inscrite)
            return True
        except ValueError:
            pass
    if not cle_annoncee:
        raise ErreurApi(403, "hors_perimetre", "Serveur non inscrit")
    try:
        verify(enveloppe, cle_annoncee)
    except ValueError:
        raise ErreurApi(401, "jeton_invalide", "Signature invalide") from None
    await conn.execute(
        "INSERT INTO editeur.demandes (serveur, cle_publique) VALUES (%s, %s) ON CONFLICT (serveur) DO UPDATE"
        " SET cle_publique = EXCLUDED.cle_publique, derniere_le = now(), envois = editeur.demandes.envois + 1",
        (serveur, cle_annoncee),
    )
    return False


def _recent(quand: datetime) -> bool:
    maintenant = datetime.now(UTC)
    return maintenant - DECALAGE <= quand <= maintenant + DECALAGE


@router.post("/v1/rapports")
async def recevoir_rapport(request: Request, settings: Settings = Depends(get_settings)) -> dict:
    enveloppe, brut = await envoi_verifie(request)
    try:
        envoi = Envoi.model_validate(brut)
    except ValidationError:
        raise ErreurApi(422, "saisie_invalide", "Rapport hors contrat") from None
    if not _recent(envoi.sent_at):
        raise ErreurApi(422, "saisie_invalide", "Rapport daté hors délai (horloge du serveur ?)")
    cle = request.headers.get("X-Cle-Serveur")   # annoncée par le relais pour l'inscription ; jamais crue seule
    async with open_context(settings) as ctx:
        if not await _authentifier(ctx.conn, enveloppe, envoi.server, cle):
            # Demande enregistrée (autocommit) ; le relais affiche « en attente d'inscription »
            raise ErreurApi(403, "hors_perimetre", "Serveur en attente d'inscription par l'éditeur")
        await ctx.conn.execute(
            "INSERT INTO editeur.rapports (serveur, envoye_le, rapport) VALUES (%s, %s, %s)",
            (envoi.server, envoi.sent_at, json.dumps(envoi.report.model_dump(mode="json"))),
        )
        await ctx.conn.execute("DELETE FROM editeur.rapports WHERE serveur = %s AND recu_le < now() - %s",
                               (envoi.server, CONSERVATION))
        await rafraichir(ctx.conn, envoi.server)
        en_attente = await file_ordres.remettre(ctx.conn, envoi.server)
        await file_ordres.rafraichir(ctx.conn, envoi.server)
    return ReponseConsole.model_validate({"ordres": en_attente}).model_dump()


@router.post("/v1/resultats")
async def recevoir_resultats(request: Request, settings: Settings = Depends(get_settings)) -> dict:
    enveloppe, brut = await envoi_verifie(request)
    try:
        envoi = EnvoiResultats.model_validate(brut)
    except ValidationError:
        raise ErreurApi(422, "saisie_invalide", "Résultats hors contrat") from None
    if not _recent(envoi.sent_at):
        raise ErreurApi(422, "saisie_invalide", "Résultats datés hors délai")
    async with open_context(settings) as ctx:
        if not await _authentifier(ctx.conn, enveloppe, envoi.server, None):
            raise ErreurApi(403, "hors_perimetre", "Serveur non inscrit")
        for r in envoi.results:
            await ctx.conn.execute(
                "INSERT INTO editeur.resultats (serveur, ordre, resultat) VALUES (%s, %s, %s)"
                " ON CONFLICT (serveur, ordre) DO UPDATE SET resultat = EXCLUDED.resultat, recu_le = now()",
                (envoi.server, r.id, json.dumps(r.model_dump(mode="json"))),
            )
        await file_ordres.rafraichir(ctx.conn, envoi.server)
    return {"recus": len(envoi.results)}


# ---------------------------------------------------------------- Serveurs (ressource du portail)
class Serveur(BaseModel):
    model_config = ConfigDict(extra="forbid", title="Serveur client")

    name: str = Field(pattern=HOTE, max_length=253, title="Serveur",
                      description="Hôte public du serveur (CA_PUBLIC_URL), choisi parmi les demandes d'inscription")
    client: str = Field(min_length=1, max_length=120, title="Client")
    note: str = Field(default="", max_length=500, title="Note")


async def _demandes(ctx: Context) -> dict[str, dict]:
    lignes = await (await ctx.conn.execute(
        "SELECT serveur, cle_publique, premiere_le, derniere_le, envois FROM editeur.demandes ORDER BY serveur"
    )).fetchall()
    return {r["serveur"]: r for r in lignes}


async def _schema(ctx: Context, schema: dict) -> dict:
    demandes = await _demandes(ctx)
    inscrits = set(await ctx.definitions(KIND))
    choix = sorted(set(demandes) | inscrits)
    if choix:
        schema["properties"]["name"]["enum"] = choix
    else:
        schema["properties"]["name"]["description"] = (
            "Aucune demande d'inscription : réglez la console sur le serveur client (relais), puis revenez.")
    return schema


async def _check(ctx: Context, serveur: Serveur) -> None:
    if serveur.name in await ctx.definitions(KIND):
        return
    if serveur.name not in await _demandes(ctx):
        raise ValueError("Ce serveur n'a pas encore envoyé de rapport signé : aucune clé à inscrire")


async def _saved(ctx: Context, avant: dict | None, serveur: Serveur, acteur: str) -> None:
    """Première inscription : la clé de la demande devient la clé du serveur ; la demande disparaît."""
    if await _cle_du_serveur(ctx.conn, serveur.name):
        return
    demande = (await _demandes(ctx)).get(serveur.name)
    if demande is None:
        raise ValueError("Demande d'inscription disparue : réessayer après le prochain rapport du serveur")
    await ctx.conn.execute(
        "INSERT INTO editeur.cles (serveur, cle_publique, inscrit_par) VALUES (%s, %s, %s)",
        (serveur.name, demande["cle_publique"], acteur),
    )
    await ctx.conn.execute("DELETE FROM editeur.demandes WHERE serveur = %s", (serveur.name,))


async def _remove(ctx: Context, serveur: Serveur) -> None:
    await ctx.conn.execute("DELETE FROM editeur.cles WHERE serveur = %s", (serveur.name,))


def _age(depuis: datetime, maintenant: datetime) -> str:
    minutes = int((maintenant - depuis).total_seconds() // 60)
    return f"{minutes} min" if minutes < 120 else f"{minutes // 60} h" if minutes < 2880 else f"{minutes // 1440} j"


def etat(rapport: dict | None, recu_le: datetime | None, nouvelle_cle: bool, maintenant: datetime) -> dict:
    """État affiché d'un serveur à partir de son dernier rapport (fonction pure, testée)."""
    if nouvelle_cle:
        return {"state": "error", "detail": "Rapport signé par une AUTRE clé (serveur réinstallé ?) : refusé, à vérifier"}
    if rapport is None or recu_le is None:
        return {"state": "error", "detail": "Aucun rapport reçu depuis l'inscription"}
    alertes, avertissements = [], []
    if maintenant - recu_le > RAPPORT_ABSENT:
        alertes.append(f"plus de rapport depuis {_age(recu_le, maintenant)}")
    en_panne = [c["key"] for c in rapport.get("components", []) if c.get("state") == "error"]
    a_voir = [c["key"] for c in rapport.get("components", []) if c.get("state") == "warning"]
    if en_panne:
        alertes.append("en panne : " + ", ".join(en_panne))
    if a_voir:
        avertissements.append("à surveiller : " + ", ".join(a_voir))
    sauvegarde = rapport.get("backup") or {}
    fin = sauvegarde.get("last_success")
    if sauvegarde.get("state") == "error" or not fin:
        alertes.append("sauvegarde en échec")
    elif maintenant - datetime.fromisoformat(fin) > SAUVEGARDE_ANCIENNE:
        avertissements.append(f"dernière sauvegarde il y a {_age(datetime.fromisoformat(fin), maintenant)}")
    abonnement = rapport.get("subscription") or {}
    if abonnement.get("state") == "error":
        alertes.append("abonnement invalide ou expiré")
    elif abonnement.get("state") == "warning":
        avertissements.append(f"abonnement à renouveler (fin {abonnement.get('valid_until')})")
    resume = (f"version {rapport.get('version', '?')} · rapport il y a {_age(recu_le, maintenant)} · "
              f"{len(abonnement.get('active') or [])} agent(s) activé(s)")
    if alertes:
        return {"state": "error", "detail": " ; ".join(alertes + avertissements) + f" — {resume}"}
    if avertissements:
        return {"state": "warning", "detail": " ; ".join(avertissements) + f" — {resume}"}
    return {"state": "ok", "detail": resume}


async def _apply(ctx: Context, serveur: Serveur, secret_fields: list[str]) -> dict:
    return await _etat_du_serveur(ctx.conn, serveur.name)


async def _etat_du_serveur(conn, serveur: str) -> dict:
    ligne = await (await conn.execute(
        "SELECT rapport, recu_le FROM editeur.rapports WHERE serveur = %s ORDER BY recu_le DESC LIMIT 1", (serveur,),
    )).fetchone()
    demande = await (await conn.execute("SELECT 1 FROM editeur.demandes WHERE serveur = %s", (serveur,))).fetchone()
    return etat(ligne["rapport"] if ligne else None, ligne["recu_le"] if ligne else None, demande is not None,
                datetime.now(UTC))


async def rafraichir(conn, serveur: str | None = None) -> int:
    """Recalcule l'état affiché des serveurs inscrits (tous, ou un seul) : à chaque rapport, et régulièrement pour
    voir un serveur qui se tait. Écrit seulement la colonne d'état de la ressource, jamais sa définition."""
    noms = [r["name"] for r in await (await conn.execute(
        "SELECT name FROM ca.resources WHERE kind = %s AND (%s::text IS NULL OR name = %s)", (KIND, serveur, serveur),
    )).fetchall()]
    for nom in noms:
        await conn.execute("UPDATE ca.resources SET status = %s WHERE kind = %s AND name = %s",
                           (Jsonb(await _etat_du_serveur(conn, nom)), KIND, nom))
    return len(noms)


@asynccontextmanager
async def _veille(settings: Settings):
    """Toutes les 5 minutes : états recalculés (un serveur muet passe en erreur après RAPPORT_ABSENT)."""
    async def boucle():
        while True:
            await asyncio.sleep(300)
            try:
                async with open_context(settings) as ctx:
                    await rafraichir(ctx.conn)
                    await file_ordres.rafraichir(ctx.conn)
            except Exception:  # noqa: BLE001 — la veille ne doit jamais arrêter l'application
                log.exception("Flotte : états non recalculés")

    tache = asyncio.create_task(boucle())
    try:
        yield
    finally:
        tache.cancel()


serveurs = Resource(
    kind=KIND,
    label="Serveur client",
    plural="Serveurs clients",
    icon="server",
    menu="Flotte",
    description="Serveurs company_assistant des clients : santé, sauvegarde, abonnement, d'après leurs rapports signés.",
    model=Serveur,
    check=_check,
    apply=_apply,
    remove=_remove,
    schema=_schema,
    saved=_saved,
)

plugin = Plugin(name="flotte", router=router, resources=[serveurs, file_ordres.ordres], lifespan=_veille)
