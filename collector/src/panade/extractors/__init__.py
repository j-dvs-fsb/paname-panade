"""Extracteurs : du déterministe, sans modèle. Un extracteur par mutualisation, pas par musée.

Un extracteur expose :
    convient(lieu) -> bool
    extraire(page_html, url_page, aujourdhui) -> list[ExpoBrute]     (ou extraire_pour(lieu_id, ...))
    source(lieu) -> str                                             (facultatif : sinon lieu["expos_url"])
et déclare pour chaque champ d'où il le tient (`provenance`) : c'est `validate` qui
traduit cette provenance en score de confiance.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from types import ModuleType


# Pictogrammes d'accessibilité, logos et icônes : ce ne sont pas des photos d'exposition.
PAS_UNE_PHOTO = re.compile(r"picto|favicon|apple-touch-icon|mobilite(%20|[-_ ])reduite|\.svg(\?|#|$)|\.ico(\?|#|$)", re.I)


@dataclass
class ExpoBrute:
    titre: str
    url: str | None = None
    image_url: str | None = None
    date_debut: str | None = None
    date_fin: str | None = None
    description: str | None = None
    portee: str = "temporaire"
    provenance: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        if self.image_url and PAS_UNE_PHOTO.search(self.image_url):
            self.image_url = None


def disponibles() -> dict[str, ModuleType]:
    from panade.extractors import generique, paris_musees, parismusees
    # L'ordre compte : le portail du réseau d'abord (il couvre les sites en maintenance), puis
    # le site propre d'un musée Paris Musées, puis la config générique.
    return {"parismusees": parismusees, "paris_musees": paris_musees, "generique": generique}


def choisir(lieu) -> tuple[str, ModuleType] | None:
    """L'extracteur d'un lieu, ou None. Un lieu T4 n'a jamais d'extracteur : c'est du manuel."""
    if lieu["tier"] == "T4":
        return None
    for nom, module in disponibles().items():
        if module.convient(lieu):
            return nom, module
    return None


__all__ = ["ExpoBrute", "choisir", "disponibles", "date"]
