"""Les agents IA : le Collecteur (`a-visiter`, `deposer`) et le Relecteur (`a-relire`, `relire`).

Le Collecteur lit les sites dans Chrome et remplit des fiches JSON. Le Relecteur les contrôle :
une fiche complète et approuvée est publiée sans intervention humaine, une fiche incomplète attend.
Ce module est leur seule porte vers la base. La gratuité reste calculée par `gratuite.py`, une
correction humaine n'est jamais écrasée.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from pydantic import BaseModel, ConfigDict, Field, model_validator

from panade.collect import Resultat, _inserer, _mettre_a_jour
from panade.extractors import ExpoBrute, choisir
from panade.http import AccesRefuse, ErreurReseau
from panade.models import IsoDate, Url
from panade.validate import _normaliser

NOM = "agent"
MARQUE = "lu par l'agent"        # dans runs.erreur : distingue ses visites de celles des extracteurs
IMAGE_MAX = 5 * 1024 * 1024      # au-delà, le site affiche son image de remplacement
REPOS_JOURS = 7                  # un lieu lu par l'agent n'est pas reproposé avant
MOIS = ("janv", "fev", "mars", "avr", "mai", "juin", "juil", "aou", "sept", "oct", "nov", "dec")
MOIS_COURTS = {"janv": "jan", "sept": "sep"}


class FicheExpo(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    titre: str = Field(min_length=2, max_length=300)
    url: Url | None = None
    date_debut: IsoDate | None = None
    date_fin: IsoDate | None = None
    preuve_dates: str | None = None      # le passage de la page, recopié tel quel
    description: str | None = Field(default=None, max_length=1200)
    image_url: Url | None = None
    portee: str = Field(default="temporaire", pattern="^(temporaire|permanent)$")

    @model_validator(mode="after")
    def _dates_prouvees(self):
        if self.date_debut and self.date_fin and self.date_fin < self.date_debut:
            raise ValueError("date_fin précède date_debut")
        for champ in ("date_debut", "date_fin"):
            valeur = getattr(self, champ)
            if valeur and provenance_date(str(valeur), self.preuve_dates) is None:
                raise ValueError(f"{champ} {valeur} : le mois n'apparaît pas dans preuve_dates")
        return self


class Visite(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    lieu_id: str
    url: Url
    constat: str = ""
    acces: str = Field(default="ok", pattern="^(ok|bloque)$")
    expos: list[FicheExpo] = []


class Depot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    visites: list[Visite]


def provenance_date(iso: str, preuve: str | None) -> str | None:
    """À quel point la citation prouve la date. None : elle ne la prouve pas du tout."""
    texte = unicodedata.normalize("NFKD", preuve or "").encode("ascii", "ignore").decode().lower()
    annee, mois, jour = iso.split("-")
    nom = MOIS[int(mois) - 1]
    motif_mois = rf"\b{MOIS_COURTS.get(nom, nom)}[a-z]*"
    numerique = rf"\b0?{int(jour)}[/.]0?{int(mois)}\b"
    if not re.search(motif_mois, texte) and not re.search(numerique, texte):
        return None
    # « Du 4 au 20 décembre » : le jour peut être loin du mois, sa présence suffit.
    if not re.search(rf"\b0?{int(jour)}(er)?\b", texte):
        return "incertaine"                       # « jusqu'en octobre 2027 »
    return "agent" if annee in texte else "texte_fr_annee_deduite"


def a_visiter(con, aujourdhui: date) -> list[dict]:
    """Les lieux où le code ne suffit pas, avec la raison et ce que la base connaît déjà."""
    limite = (aujourdhui - timedelta(days=REPOS_JOURS)).isoformat()
    liste = []
    for lieu in con.execute("SELECT * FROM lieux ORDER BY id").fetchall():
        if con.execute("SELECT 1 FROM runs WHERE lieu_id = ? AND erreur LIKE ? AND demarre_le >= ?",
                       (lieu["id"], MARQUE + "%", limite)).fetchone():
            continue
        dernier = con.execute("SELECT statut, erreur FROM runs WHERE lieu_id = ? AND (erreur IS NULL OR erreur NOT LIKE ?)"
                              " ORDER BY id DESC LIMIT 1", (lieu["id"], MARQUE + "%")).fetchone()
        if choisir(lieu) is None:
            raison = "sans extracteur"
        elif dernier is None:
            continue
        elif dernier["statut"] == "vide":
            raison = "l'extracteur ne trouve rien"
        elif dernier["statut"] in ("erreur", "interdit"):
            raison = dernier["erreur"] or dernier["statut"]
        else:
            continue
        connues = con.execute("SELECT titre, date_fin FROM expositions WHERE lieu_id = ? AND etat <> 'rejete' "
                              "AND (date_fin IS NULL OR date_fin >= ?)", (lieu["id"], aujourdhui.isoformat())).fetchall()
        liste.append({"lieu_id": lieu["id"], "nom": lieu["nom"], "url": lieu["expos_url"], "raison": raison,
                      "deja_connues": [dict(c) for c in connues]})
    return liste


@dataclass
class RapportDepot:
    resultats: list[Resultat] = field(default_factory=list)
    remarques: list[str] = field(default_factory=list)


def deposer(con, depot: Depot, client=None, *, maintenant: datetime | None = None) -> RapportDepot:
    """Range un dépôt, tout ou rien. `client` : ClientPoli pour vérifier liens et photos (None : pas de réseau)."""
    maintenant = maintenant or datetime.now(timezone.utc)
    jour = maintenant.date().isoformat()
    inconnus = [v.lieu_id for v in depot.visites
                if not con.execute("SELECT 1 FROM lieux WHERE id = ?", (v.lieu_id,)).fetchone()]
    if inconnus:
        raise ValueError(f"lieu inconnu : {', '.join(inconnus)}")
    rapport = RapportDepot()
    # Le réseau d'abord, la base ensuite : aucune transaction ouverte pendant les vérifications.
    pretes = [(v, [_preparer(v, f, client, rapport) for f in v.expos]) for v in depot.visites]
    with con:
        for visite, expos in pretes:
            statut = "erreur" if visite.acces == "bloque" else "ok" if expos else "vide"
            r = Resultat(visite.lieu_id, statut, visite.constat, len(expos))
            for expo in expos:
                existante = _retrouver(con, visite.lieu_id, expo)
                if existante is None:
                    _inserer(con, visite.lieu_id, NOM, expo, jour)
                    r.nouveaux += 1
                else:
                    change, renvoyee = _mettre_a_jour(con, existante, NOM, expo, jour)
                    r.modifies += change
                    r.renvoyes_en_revue += renvoyee
            con.execute("INSERT INTO runs (lieu_id, demarre_le, duree_ms, statut, items_trouves, erreur, url)"
                        " VALUES (?, ?, 0, ?, ?, ?, ?)",
                        (visite.lieu_id, maintenant.strftime("%Y-%m-%dT%H:%M:%SZ"), statut, len(expos),
                         MARQUE + (f" : {visite.constat}" if visite.constat else ""), str(visite.url)))
            rapport.resultats.append(r)
    return rapport


def _retrouver(con, lieu_id: str, expo: ExpoBrute):
    lignes = con.execute("SELECT * FROM expositions WHERE lieu_id = ?", (lieu_id,)).fetchall()
    for ligne in lignes:
        if expo.url and ligne["url"] == expo.url:
            return ligne
    titre = _normaliser(expo.titre)
    return next((l for l in lignes if _normaliser(l["titre"]) == titre), None)


def _preparer(visite: Visite, fiche: FicheExpo, client, rapport: RapportDepot) -> ExpoBrute:
    url = str(fiche.url) if fiche.url else None
    image = str(fiche.image_url) if fiche.image_url else None
    qui = f"{visite.lieu_id} / {fiche.titre}"
    if client and url and _etat_lien(client, url) == "casse":
        rapport.remarques.append(f"{qui} : lien cassé, retiré ({url})")
        url = None
    if client and image and (etat := _etat_lien(client, image, image=True)) in ("casse", "lourde"):
        raison = "introuvable" if etat == "casse" else "de plus de 5 Mo (prendre une version réduite)"
        rapport.remarques.append(f"{qui} : photo {raison}, retirée ({image})")
        image = None
    if not image:
        rapport.remarques.append(f"{qui} : sans photo")
    provenance = {"titre": NOM, "portee": NOM}
    if url:
        provenance["url"] = NOM
    for champ in ("date_debut", "date_fin"):
        if getattr(fiche, champ):
            provenance[champ] = provenance_date(str(getattr(fiche, champ)), fiche.preuve_dates)
    if fiche.description:
        provenance["description"] = NOM
    if image:
        provenance["image_url"] = NOM
    return ExpoBrute(titre=fiche.titre, url=url, image_url=image, description=fiche.description, portee=fiche.portee,
                     date_debut=str(fiche.date_debut) if fiche.date_debut else None,
                     date_fin=str(fiche.date_fin) if fiche.date_fin else None, provenance=provenance)


def _etat_lien(client, url: str, *, image: bool = False) -> str:
    """ok, casse, ou inconnu : un site qui refuse le robot (403) n'a pas forcément un lien mort."""
    try:
        r = client.get(url)
    except (AccesRefuse, ErreurReseau):
        return "inconnu"
    if r.statut in (404, 410):
        return "casse"
    if not r.ok or "<title>Request Rejected</title>" in r.texte[:200]:    # pare-feu qui répond 200 (Musée Postal)
        return "inconnu"
    if not image:
        return "ok"
    if not r.type_contenu.startswith("image/"):
        return "casse"
    # les commandes de dépôt lisent jusqu'à IMAGE_MAX : une lecture tronquée est donc trop lourde
    trop_lourde = r.tronque or int(r.entetes.get("content-length") or 0) > IMAGE_MAX
    return "lourde" if trop_lourde else "ok"


DESCRIPTION_MIN = 60      # en dessous, c'est un sous-titre, pas une description


class Relecture(BaseModel):
    """Le verdict du relecteur sur une fiche, avec ses corrections éventuelles."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: int
    verdict: str = Field(pattern="^(publier|attendre|ecarter)$")
    motif: str = ""
    titre: str | None = Field(default=None, min_length=2, max_length=300)
    portee: str | None = Field(default=None, pattern="^(temporaire|permanent)$")
    url: Url | None = None
    image_url: Url | None = None
    description: str | None = Field(default=None, max_length=1200)
    date_debut: IsoDate | None = None
    date_fin: IsoDate | None = None
    preuve_dates: str | None = None

    @model_validator(mode="after")
    def _coherence(self):
        if self.verdict != "publier" and not self.motif:
            raise ValueError("un verdict autre que « publier » demande un motif")
        for champ in ("date_debut", "date_fin"):
            valeur = getattr(self, champ)
            if valeur and provenance_date(str(valeur), self.preuve_dates) is None:
                raise ValueError(f"{champ} {valeur} : le mois n'apparaît pas dans preuve_dates")
        return self


class Relectures(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relectures: list[Relecture]


def manques(expo, aujourdhui: date) -> list[str]:
    """Ce qui empêche une fiche d'être publiée sans personne."""
    # « À partir du 28 janvier » : avant l'ouverture, le musée n'annonce pas toujours la fin.
    a_venir = (expo["date_debut"] or "") > aujourdhui.isoformat()
    absents = []
    if expo["portee"] == "temporaire" and not expo["date_fin"] and not a_venir:
        absents.append("date de fin")
    if not expo["url"]:
        absents.append("lien")
    if not expo["image_url"]:
        absents.append("photo")
    if len(expo["description"] or "") < DESCRIPTION_MIN:
        absents.append("description")
    return absents


def a_relire(con, aujourdhui: date) -> list[dict]:
    """Les fiches en attente, et les publiées encore incomplètes. Une fiche laissée de côté revient après 7 jours."""
    limite = (aujourdhui - timedelta(days=REPOS_JOURS)).isoformat()
    liste = []
    for e in con.execute("SELECT * FROM expositions WHERE etat <> 'rejete' AND (date_fin IS NULL OR date_fin >= ?) "
                         "ORDER BY lieu_id, id", (aujourdhui.isoformat(),)).fetchall():
        provenance = json.loads(e["provenance"] or "{}")
        absents = manques(e, aujourdhui)
        if provenance.get("relu") == "humain" or (e["etat"] == "publie" and not absents):
            continue
        if provenance.get("laissee_le", "") >= limite:
            continue
        fiche = {c: e[c] for c in ("id", "lieu_id", "titre", "portee", "date_debut", "date_fin", "url", "image_url",
                                   "description", "etat") if e[c] is not None}
        liste.append({**fiche, "motif": e["motif_revue"], "manque": absents})
    return liste


def relire(con, relectures: Relectures, client=None, *, aujourdhui: date | None = None) -> list[str]:
    """Applique les verdicts, tout ou rien. `validate` publie ensuite les fiches approuvées et complètes."""
    jour = (aujourdhui or date.today()).isoformat()
    lignes = {r.id: con.execute("SELECT * FROM expositions WHERE id = ?", (r.id,)).fetchone() for r in relectures.relectures}
    inconnues = [str(i) for i, ligne in lignes.items() if ligne is None]
    if inconnues:
        raise ValueError(f"exposition inconnue : {', '.join(inconnues)}")
    pretes = []
    for r in relectures.relectures:      # le réseau d'abord, la base ensuite
        corrections = {c: str(getattr(r, c)) for c in ("titre", "portee", "url", "image_url", "description", "date_debut", "date_fin")
                       if getattr(r, c) is not None}
        for champ in ("url", "image_url"):
            if client and champ in corrections and _etat_lien(client, corrections[champ], image=champ == "image_url") in ("casse", "lourde"):
                corrections.pop(champ)
        pretes.append((r, corrections))
    bilan = []
    with con:
        for r, corrections in pretes:
            ligne = dict(lignes[r.id])
            provenance = json.loads(ligne["provenance"] or "{}")
            if provenance.get("relu") == "humain" or ligne["etat"] == "rejete":
                bilan.append(f"{r.id} : déjà tranchée, laissée telle quelle")
                continue
            if r.verdict == "ecarter":
                con.execute("UPDATE expositions SET etat = 'rejete', motif_revue = ? WHERE id = ?",
                            (f"écartée par le relecteur : {r.motif}", r.id))
                bilan.append(f"{r.id} : écartée ({r.motif})")
                continue
            corrections = {c: v for c, v in corrections.items() if provenance.get(c) != "humain"}
            for champ, valeur in corrections.items():
                ligne[champ] = valeur
                provenance[champ] = NOM
            if ligne["portee"] == "permanent":
                ligne["date_debut"] = ligne["date_fin"] = None
            absents = manques(ligne, date.fromisoformat(jour))
            if r.verdict == "publier" and not absents:
                provenance["relu"] = NOM
                provenance.pop("laissee_le", None)
                etat, motif = "en_revue", None       # validate la promeut et fige sa gratuité
                bilan.append(f"{r.id} : approuvée")
            else:
                provenance["laissee_le"] = jour
                raison = r.motif if r.verdict == "attendre" else "incomplète, manque : " + ", ".join(absents)
                # Une fiche déjà en ligne à qui il manque une photo y reste ; un doute du relecteur la retire.
                garde = ligne["etat"] == "publie" and r.verdict == "publier"
                etat, motif = ("publie", ligne["motif_revue"]) if garde else ("en_revue", raison)
                bilan.append(f"{r.id} : en attente ({raison})")
            con.execute("UPDATE expositions SET titre = ?, portee = ?, url = ?, image_url = ?, description = ?, date_debut = ?,"
                        " date_fin = ?, provenance = ?, etat = ?, motif_revue = ? WHERE id = ?",
                        (*(ligne[c] for c in ("titre", "portee", "url", "image_url", "description", "date_debut", "date_fin")),
                         json.dumps(provenance, ensure_ascii=False), etat, motif, r.id))
    return bilan
