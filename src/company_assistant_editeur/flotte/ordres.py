"""Flotte, étape 3 : file d'ordres (docs/console.md du cœur).

Décision de l'éditeur (07/12/2026, option b) : la Flotte signe ELLE-MÊME les seuls ordres sans effet sur les données
ni sur l'offre (`OPERATIONS_ACTIONS` du contrat : sauvegarde, redémarrage), avec la clé d'EXPLOITATION : clé Ed25519
non exportable du moteur transit d'OpenBao de ca-manager (`flotte-exploitation`), que l'app ne peut que faire signer
(politique `flotte`, scripts/openbao-flotte.sh). Abonnement, paquet et mise à jour restent signés hors ligne par
l'éditeur (étape 2). Les serveurs n'acceptent la clé d'exploitation que si sa clé publique est dans leur contrat
(`OPERATIONS_PUBLIC_KEYS`) : chaque ordre signé ici est revérifié avec ces clés avant d'entrer dans la file.

Un ordre est une fiche du portail (menu Flotte), définitive une fois créée. Il est remis au relais du serveur avec
la réponse à chaque rapport, jusqu'à son résultat ou son expiration ; le serveur ignore ceux qu'il connaît déjà.
Supprimer la fiche retire l'ordre de la file ; un ordre déjà relevé par le serveur s'exécute quand même.
"""

import base64
import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from company_assistant.core.resources import Context, Resource
from company_assistant.gestion import contrat
from company_assistant.gestion.contrat import SERVICES, Enveloppe, canonical, check_order

KIND = "flotte-ordre"
CLE = "flotte-exploitation"     # clé du moteur transit ca-transit
MAX_REMISE = 20                 # contrat : 20 ordres au plus par réponse


def cles_du_contrat() -> tuple[str, ...]:
    """Clés d'exploitation que les serveurs acceptent (contrat livré) ; remplacé dans les tests."""
    return contrat.OPERATIONS_PUBLIC_KEYS


class Ordre(BaseModel):
    model_config = ConfigDict(extra="forbid", title="Ordre")

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{2,40}$", title="Repère",
                      description="Nom court de l'ordre (ex. sauvegarde-avant-maj), unique")
    serveur: str = Field(max_length=253, title="Serveur", description="Serveur client inscrit")
    action: Literal["sauvegarde", "redemarrer"] = Field(
        title="Action", description="Signées par la Flotte : sauvegarde et redémarrage seulement ; abonnement, paquet "
        "et mise à jour sont signés hors ligne par l'éditeur")
    a_redemarrer: Literal[SERVICES] | None = Field(  # type: ignore[valid-type]
        default=None, title="Service à redémarrer",
        description="Pour un redémarrage seulement ; il attend une fenêtre de maintenance du client")
    validite_heures: int = Field(default=72, ge=1, le=720, title="Validité (heures)",
                                 description="Au-delà, le serveur refuse l'ordre (30 jours au plus)")

    @model_validator(mode="after")
    def _service(self) -> "Ordre":
        if (self.action == "redemarrer") != (self.a_redemarrer is not None):
            raise ValueError("Un service à redémarrer, et seulement pour un redémarrage")
        return self


# ---------------------------------------------------------------- Signature (OpenBao transit)
async def signer(coffre, payload: dict) -> Enveloppe:
    """Enveloppe signée par la clé d'exploitation ; la clé privée ne sort pas d'OpenBao."""
    reponse = await coffre.transit(f"sign/{CLE}", {"input": base64.b64encode(canonical(payload)).decode()})
    signature = str(reponse.get("signature") or "")
    if not signature.startswith("vault:v"):
        raise ValueError("Signature refusée par le coffre (clé flotte-exploitation, scripts/openbao-flotte.sh)")
    return Enveloppe(payload=payload, signature=signature.split(":", 2)[2])


async def preparer(coffre, ordre: Ordre, maintenant: datetime) -> tuple[str, Enveloppe]:
    """Identifiant et enveloppe d'un ordre, revérifiée comme le fera le serveur (clés de SON contrat)."""
    action = {"type": ordre.action} | ({"service": ordre.a_redemarrer} if ordre.a_redemarrer else {})
    oid = f"{ordre.name}-{secrets.token_hex(4)}"
    payload = contrat.Ordre(id=oid, server=ordre.serveur, issued_at=maintenant,
                            expires_at=maintenant + timedelta(hours=ordre.validite_heures),
                            action=action).model_dump(mode="json")
    enveloppe = await signer(coffre, payload)
    try:
        check_order(enveloppe, ordre.serveur, maintenant, operations_keys=cles_du_contrat())
    except ValueError as exc:
        raise ValueError("Les serveurs refuseraient cet ordre : la clé d'exploitation du coffre n'est pas dans "
                         "OPERATIONS_PUBLIC_KEYS du contrat livré (mettre à jour le cœur)") from exc
    return oid, enveloppe


# ---------------------------------------------------------------- File
async def remettre(conn, serveur: str) -> list[dict]:
    """Ordres à remettre au relais avec la réponse à son rapport : ni résultat, ni expirés, ni retirés."""
    lignes = await (await conn.execute(
        "SELECT o.id, o.enveloppe FROM editeur.ordres o WHERE o.serveur = %s AND o.annule_le IS NULL"
        " AND o.expire_le > now() AND NOT EXISTS (SELECT 1 FROM editeur.resultats r"
        " WHERE r.serveur = o.serveur AND r.ordre = o.id) ORDER BY o.emis_le LIMIT %s", (serveur, MAX_REMISE),
    )).fetchall()
    if lignes:
        await conn.execute("UPDATE editeur.ordres SET remis_le = now(), remises = remises + 1 WHERE id = ANY(%s)",
                           ([r["id"] for r in lignes],))
    return [r["enveloppe"] for r in lignes]


def _quand(d: datetime) -> str:
    return d.astimezone(UTC).strftime("%d/%m %H:%M UTC")


def etat_ordre(ligne: dict | None, resultat: dict | None, maintenant: datetime) -> dict:
    """État affiché d'un ordre (fonction pure, testée). Chaque état porte son libellé : ceux du portail par défaut
    (« Opérationnel », « À compléter »…) décrivent une configuration, pas une opération ponctuelle."""
    if ligne is None:
        return {"state": "error", "label": "Absent", "detail": "Ordre absent de la file"}
    if resultat:
        detail = resultat.get("detail") or ""
        statut = resultat.get("status")
        if statut == "ok":
            return {"state": "ok", "label": "Fait", "detail": f"Fait : {detail}"}
        libelle = {"refuse": "Refusé par le serveur", "echec": "En échec", "expire": "Expiré avant exécution"}
        court = {"refuse": "Refusé", "echec": "En échec", "expire": "Expiré"}
        return {"state": "error", "label": court.get(statut, "Erreur"),
                "detail": f"{libelle.get(statut, statut)} : {detail}".rstrip(" :")}
    if ligne["annule_le"]:
        return {"state": "disabled", "label": "Retiré", "detail": "Retiré de la file" + (
            f" (déjà relevé le {_quand(ligne['remis_le'])} : il peut s'exécuter)" if ligne["remis_le"] else "")}
    if maintenant > ligne["expire_le"]:
        return {"state": "error", "label": "Expiré", "detail": "Expiré sans résultat" + (
            f" (relevé le {_quand(ligne['remis_le'])})" if ligne["remis_le"] else " (jamais relevé par le serveur)")}
    if not ligne["remis_le"]:
        return {"state": "waiting", "label": "En file", "detail": f"En file jusqu'au {_quand(ligne['expire_le'])} : pas encore relevé"}
    attente = " ; un redémarrage attend une fenêtre de maintenance du client" if ligne["type"] == "redemarrer" else ""
    return {"state": "waiting", "label": "En cours", "detail": f"Relevé le {_quand(ligne['remis_le'])}, résultat attendu{attente}"}


async def _etat(conn, repere: str) -> dict:
    ligne = await (await conn.execute(
        "SELECT o.*, r.resultat FROM editeur.ordres o LEFT JOIN editeur.resultats r"
        " ON r.serveur = o.serveur AND r.ordre = o.id WHERE o.repere = %s", (repere,),
    )).fetchone()
    return etat_ordre(ligne, ligne["resultat"] if ligne else None, datetime.now(UTC))


async def rafraichir(conn, serveur: str | None = None) -> None:
    """Recalcule l'état affiché des ordres (d'un serveur ou de tous) : remise, résultat, expiration."""
    lignes = await (await conn.execute(
        "SELECT r.name FROM ca.resources r JOIN editeur.ordres o ON o.repere = r.name"
        " WHERE r.kind = %s AND (%s::text IS NULL OR o.serveur = %s)", (KIND, serveur, serveur),
    )).fetchall()
    for r in lignes:
        await conn.execute("UPDATE ca.resources SET status = %s WHERE kind = %s AND name = %s",
                           (Jsonb(await _etat(conn, r["name"])), KIND, r["name"]))


# ---------------------------------------------------------------- Ressource du portail
async def _inscrits(conn) -> list[str]:
    return [r["serveur"] for r in await (await conn.execute(
        "SELECT serveur FROM editeur.cles ORDER BY serveur")).fetchall()]


async def _schema(ctx: Context, schema: dict) -> dict:
    inscrits = await _inscrits(ctx.conn)
    if inscrits:
        schema["properties"]["serveur"]["enum"] = inscrits
    else:
        schema["properties"]["serveur"]["description"] = "Aucun serveur inscrit (Flotte → Serveurs clients)"
    return schema


async def _check(ctx: Context, ordre: Ordre) -> None:
    if ordre.serveur not in await _inscrits(ctx.conn):
        raise ValueError("Serveur non inscrit")
    if ordre.name not in await ctx.definitions(KIND) and await (await ctx.conn.execute(
            "SELECT 1 FROM editeur.ordres WHERE repere = %s", (ordre.name,))).fetchone():
        raise ValueError("Repère déjà pris par un ordre passé : en choisir un autre")


async def _saved(ctx: Context, avant: dict | None, ordre: Ordre, acteur: str) -> None:
    """Création seulement (fiche définitive) : signé par le coffre, revérifié, mis en file."""
    if avant is not None:
        return
    maintenant = datetime.now(UTC)
    oid, enveloppe = await preparer(ctx.secrets, ordre, maintenant)
    p = enveloppe.payload
    await ctx.conn.execute(
        "INSERT INTO editeur.ordres (id, repere, serveur, type, enveloppe, signe_par, emis_le, expire_le, emis_par)"
        " VALUES (%s, %s, %s, %s, %s, 'exploitation', %s, %s, %s)",
        (oid, ordre.name, ordre.serveur, ordre.action, Jsonb(enveloppe.model_dump()), p["issued_at"],
         p["expires_at"], acteur),
    )


async def _apply(ctx: Context, ordre: Ordre, secret_fields: list[str]) -> dict:
    return await _etat(ctx.conn, ordre.name)


async def _remove(ctx: Context, ordre: Ordre) -> None:
    await ctx.conn.execute("UPDATE editeur.ordres SET annule_le = now() WHERE repere = %s AND annule_le IS NULL",
                           (ordre.name,))


ordres = Resource(
    kind=KIND,
    label="Ordre",
    plural="Ordres",
    icon="send",
    menu="Flotte",
    description="Ordres aux serveurs clients (sauvegarde, redémarrage), signés par la clé d'exploitation et relevés "
                "par chaque serveur avec son rapport. Définitifs une fois créés ; supprimer retire de la file.",
    model=Ordre,
    check=_check,
    apply=_apply,
    remove=_remove,
    schema=_schema,
    saved=_saved,
    fixed_fields=("serveur", "action", "a_redemarrer", "validite_heures"),
)
