"""Les fiches de musées : description, adresse, site officiel, photo, horaires.

Une passe complète au départ, puis une vérification tous les 90 jours. L'agent lit les sites
officiels et dépose ses fiches ; les horaires ne sont posés que si le lieu n'en a aucun de valable.
Le site, lui, ne prend que ce qui manque chez lui (src/services/collectorImport.js).
"""
from __future__ import annotations

from datetime import date, timedelta

from pydantic import BaseModel, ConfigDict, Field

from panade import models
from panade.agent import _etat_lien
from panade.models import Url

VERIFICATION_JOURS = 90
CHAMPS = ("site_url", "description", "adresse", "code_postal", "image_url")


class Fiche(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    lieu_id: str
    source_url: Url
    site_url: Url | None = None
    description: str | None = Field(default=None, min_length=40, max_length=400)
    adresse: str | None = Field(default=None, min_length=5, max_length=200)      # la voie seule, sans code postal
    code_postal: str | None = Field(default=None, pattern=r"^75[01]\d\d$")
    image_url: Url | None = None
    horaires: list[dict] = []


class Depot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fiches: list[Fiche]


def _a_des_horaires(con, lieu_id: str, aujourdhui: date) -> bool:
    """Des horaires dont la période est passée (« jusqu'au 14 octobre ») ne comptent plus."""
    return con.execute("SELECT 1 FROM horaires WHERE lieu_id = ? AND (valide_au IS NULL OR valide_au >= ?)",
                       (lieu_id, aujourdhui.isoformat())).fetchone() is not None


def a_completer(con, aujourdhui: date) -> list[dict]:
    limite = (aujourdhui - timedelta(days=VERIFICATION_JOURS)).isoformat()
    liste = []
    for lieu in con.execute("SELECT * FROM lieux ORDER BY id").fetchall():
        manque = [c for c in CHAMPS if not lieu[c]]
        if sans_horaires := not _a_des_horaires(con, lieu["id"], aujourdhui):
            manque.append("horaires")
        perimee = bool(lieu["fiche_verifiee_le"]) and lieu["fiche_verifiee_le"] < limite
        expires = sans_horaires and con.execute("SELECT 1 FROM horaires WHERE lieu_id = ?", (lieu["id"],)).fetchone()
        if (manque and lieu["fiche_verifiee_le"] is None) or perimee or expires:
            liste.append({"lieu_id": lieu["id"], "nom": lieu["nom"], "manque": manque, "a_reverifier": perimee,
                          "pages": [u for u in (lieu["site_url"], lieu["horaires_url"], lieu["expos_url"]) if u]})
    return liste


def deposer(con, depot: Depot, aujourdhui: date, client=None) -> list[str]:
    """Tout ou rien. Un champ absent de la fiche ne vide jamais ce que la base connaît."""
    inconnus = [f.lieu_id for f in depot.fiches if not con.execute("SELECT 1 FROM lieux WHERE id = ?", (f.lieu_id,)).fetchone()]
    if inconnus:
        raise ValueError(f"lieu inconnu : {', '.join(inconnus)}")
    bilan, pretes = [], []
    for f in depot.fiches:
        valeurs = {c: str(getattr(f, c)) for c in CHAMPS if getattr(f, c) is not None}
        for champ in ("site_url", "image_url"):
            if client and champ in valeurs:
                etat = _etat_lien(client, valeurs[champ], image=champ == "image_url")
                if etat in ("casse", "lourde"):
                    bilan.append(f"{f.lieu_id} : {champ} écarté ({etat}) {valeurs.pop(champ)}")
        horaires = [models.Horaire(lieu_id=f.lieu_id, **h).values() for h in f.horaires]
        pretes.append((f, valeurs, horaires))
    with con:
        for f, valeurs, horaires in pretes:
            valeurs |= {"fiche_source": str(f.source_url), "fiche_verifiee_le": aujourdhui.isoformat()}
            con.execute(f"UPDATE lieux SET {', '.join(f'{c} = ?' for c in valeurs)} WHERE id = ?", (*valeurs.values(), f.lieu_id))
            if horaires and not _a_des_horaires(con, f.lieu_id, aujourdhui):
                for h in horaires:
                    con.execute(f"INSERT INTO horaires ({', '.join(h)}) VALUES ({', '.join(':' + k for k in h)})", h)
            bilan.append(f"{f.lieu_id} : {len(valeurs) - 2} champ(s)" + (f", {len(horaires)} horaires" if horaires else ""))
    return bilan
