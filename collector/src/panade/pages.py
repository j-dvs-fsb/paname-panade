"""Les pages déposées à la main dans `data/pages/` : pour un site qui refuse le collecteur (mahJ).

La page est enregistrée depuis le navigateur (SingleFile, ou « Enregistrer sous »), puis lue par
l'extracteur habituel, comme si elle venait du réseau. Le lieu est reconnu à l'adresse que la page
porte. Tant que le fichier a moins de 45 jours, le site n'est pas interrogé.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

from panade import extractors, html
from panade.http import Reponse

VALIDITE_JOURS = 45
SINGLEFILE_URL = re.compile(r"^\s*url:\s*(https?://\S+)", re.M)
SINGLEFILE_DATE = re.compile(r"^\s*saved date:\s*\w{3} (\w{3} \d{1,2} \d{4})", re.M)


@dataclass
class Page:
    fichier: str
    url: str
    enregistree_le: date
    texte: str


def lire(chemin: Path) -> Page | None:
    """None si rien dans le fichier ne dit de quelle adresse il vient."""
    texte = chemin.read_text(encoding="utf-8", errors="replace")
    entete = texte[:3000]
    trouve = SINGLEFILE_URL.search(entete)
    url = trouve.group(1) if trouve else None
    if url is None:
        lien = html.lire(texte).css_first("link[rel=canonical]")
        url = lien.attributes.get("href") if lien else None
    if not url or not url.startswith("http"):
        return None
    quand = SINGLEFILE_DATE.search(entete)
    jour = datetime.strptime(quand.group(1), "%b %d %Y") if quand else datetime.fromtimestamp(chemin.stat().st_mtime)
    return Page(chemin.name, url, jour.date(), texte)


def _hote(url: str | None) -> str:
    return urlsplit(url or "").netloc.removeprefix("www.")


def par_lieu(con, dossier: str | Path, aujourdhui: date) -> tuple[dict[str, Page], list[str]]:
    """(page la plus récente de chaque lieu reconnu, remarques)."""
    pages: dict[str, Page] = {}
    remarques: list[str] = []
    dossier = Path(dossier)
    if not dossier.is_dir():
        return pages, remarques
    hotes: dict[str, list[str]] = {}
    for lieu in con.execute("SELECT * FROM lieux").fetchall():
        choix = extractors.choisir(lieu)
        if choix:
            hotes.setdefault(_hote(source(choix[1], lieu)), []).append(lieu["id"])
    for chemin in sorted(dossier.glob("*.htm*")):
        page = lire(chemin)
        lieux = hotes.get(_hote(page.url), []) if page else []
        if len(lieux) != 1:
            remarques.append(f"{chemin.name} : musée non reconnu")
        elif (aujourdhui - page.enregistree_le).days > VALIDITE_JOURS:
            remarques.append(f"{chemin.name} : page du {page.enregistree_le}, trop ancienne, à renouveler")
        elif lieux[0] not in pages or page.enregistree_le >= pages[lieux[0]].enregistree_le:
            pages[lieux[0]] = page
    return pages, remarques


def source(extracteur, lieu) -> str | None:
    return extracteur.source(lieu) if hasattr(extracteur, "source") else lieu["expos_url"]


def reponse(page: Page) -> Reponse:
    return Reponse(url=page.url, statut=200, texte=page.texte, type_contenu="text/html")
