"""Dépose l'export sur la branche `donnees` du dépôt, sans toucher à la copie de travail.

La branche ne contient qu'un fichier, `export.json`. Le site le lit à l'adresse
https://raw.githubusercontent.com/<compte>/<dépôt>/donnees/export.json. On écrit les objets git
directement (hash-object, mktree, commit-tree) : ni checkout, ni index, ni risque pour le travail en cours.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

BRANCHE = "donnees"
FICHIER = "export.json"


class EchecGit(RuntimeError):
    pass


def _git(depot: Path, *args: str, entree: str | None = None) -> str:
    r = subprocess.run(["git", "-C", str(depot), *args], input=entree, capture_output=True, text=True, timeout=120)
    if r.returncode:
        raise EchecGit((r.stderr or r.stdout).strip()[:300])
    return r.stdout.strip()


def pousser(chemin: Path, message: str, *, depot: Path | None = None, distant: str = "origin") -> bool:
    """Renvoie False si l'export distant est déjà celui-ci. Jamais de push forcé."""
    depot = depot or Path(__file__).resolve().parents[3]
    blob = _git(depot, "hash-object", "-w", str(Path(chemin).resolve()))
    arbre = _git(depot, "mktree", entree=f"100644 blob {blob}\t{FICHIER}\n")
    parent = None
    if _git(depot, "ls-remote", "--heads", distant, BRANCHE):
        _git(depot, "fetch", "--quiet", distant, BRANCHE)
        parent = _git(depot, "rev-parse", "FETCH_HEAD")
        if _git(depot, "rev-parse", f"{parent}^{{tree}}") == arbre:
            return False
    commit = _git(depot, "commit-tree", arbre, *(["-p", parent] if parent else []), "-m", message)
    _git(depot, "push", "--quiet", distant, f"{commit}:refs/heads/{BRANCHE}")
    return True
