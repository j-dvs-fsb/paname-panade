import json
import subprocess
from datetime import date, timedelta

import pytest
from pydantic import ValidationError

from panade import db, depot_git, export, musees, seed

from conftest import CLASSEUR

LIEU = "musee-picasso"
AUJ = date(2026, 12, 25)
FICHE = {"lieu_id": LIEU, "source_url": "https://p.test/infos", "site_url": "https://p.test/", "adresse": "5 rue de Thorigny",
         "code_postal": "75003", "image_url": "https://p.test/a.jpg",
         "description": "La plus grande collection au monde consacrée à Picasso, à l'hôtel Salé."}


@pytest.fixture
def base(tmp_path):
    con = db.connect(tmp_path / "a.db")
    db.init_schema(con)
    seed.importer(con, CLASSEUR)
    yield con
    con.close()


def depot(**autres):
    return musees.Depot.model_validate({"fiches": [{**FICHE, **autres}]})


def test_fiche_rangee_exportee_puis_reverifiee_apres_90_jours(base):
    assert LIEU in {f["lieu_id"] for f in musees.a_completer(base, AUJ)}
    musees.deposer(base, depot(), AUJ)
    assert LIEU not in {f["lieu_id"] for f in musees.a_completer(base, AUJ)}
    assert LIEU in {f["lieu_id"] for f in musees.a_completer(base, AUJ + timedelta(days=91))}
    base.execute("UPDATE lieux SET statut = 'verifie', verifie_le = ? WHERE id = ?", (AUJ.isoformat(), LIEU))
    (lieu,) = [l for l in export.construire(base, AUJ).contenu["lieux"] if l["id"] == LIEU]
    assert (lieu["arrondissement"], lieu["adresse"], lieu["site_url"]) == ("Paris 3e", "5 rue de Thorigny", "https://p.test/")


def test_un_champ_absent_ne_vide_rien(base):
    musees.deposer(base, depot(), AUJ)
    musees.deposer(base, depot(description=None, image_url=None), AUJ)
    l = base.execute("SELECT * FROM lieux WHERE id = ?", (LIEU,)).fetchone()
    assert l["description"] == FICHE["description"] and l["image_url"]


def test_photo_trop_lourde_ecartee(base, faux_client):
    client, _ = faux_client({"https://p.test/": "ok", "https://p.test/a.jpg":
                             (200, {"content-type": "image/jpeg", "content-length": str(9 * 1024 * 1024)}, "x")}, respecter_robots=False)
    bilan = musees.deposer(base, depot(), AUJ, client)
    assert "lourde" in bilan[0]
    assert base.execute("SELECT image_url FROM lieux WHERE id = ?", (LIEU,)).fetchone()[0] is None


@pytest.mark.parametrize("cp, attendu", [("75001", "Paris 1er"), ("75116", "Paris 16e"), ("75020", "Paris 20e"), (None, None)])
def test_arrondissement(cp, attendu):
    assert export.arrondissement(cp) == attendu


def test_code_postal_hors_paris_refuse():
    with pytest.raises(ValidationError):
        depot(code_postal="92100")


def test_base_v2_migree_sans_perte(tmp_path):
    con = db.connect(tmp_path / "v2.db")
    db.init_schema(con)
    seed.importer(con, CLASSEUR)
    n = con.execute("SELECT COUNT(*) FROM lieux").fetchone()[0]
    for c in ("site_url", "description", "adresse", "code_postal", "image_url", "fiche_source", "fiche_verifiee_le"):
        con.execute(f"ALTER TABLE lieux DROP COLUMN {c}")
    con.execute("PRAGMA user_version = 2")
    con.commit()
    assert db.init_schema(con) and con.execute("SELECT COUNT(*), COUNT(site_url) FROM lieux").fetchone()[:] == (n, 0)


def test_export_pousse_sur_la_branche_donnees(tmp_path, monkeypatch):
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.test", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t.test"}.items():
        monkeypatch.setenv(k, v)
    distant, local, f = tmp_path / "d.git", tmp_path / "l", tmp_path / "e.json"
    subprocess.run(["git", "init", "-q", "--bare", str(distant)], check=True)
    subprocess.run(["git", "init", "-q", str(local)], check=True)
    subprocess.run(["git", "-C", str(local), "remote", "add", "origin", str(distant)], check=True)
    f.write_text(json.dumps({"n": 1}))
    assert depot_git.pousser(f, "un", depot=local) and not depot_git.pousser(f, "un", depot=local)
    f.write_text(json.dumps({"n": 2}))
    assert depot_git.pousser(f, "deux", depot=local)
    lu = lambda *a: subprocess.run(["git", "-C", str(distant), *a], capture_output=True, text=True, check=True).stdout
    assert json.loads(lu("show", "donnees:export.json")) == {"n": 2} and lu("rev-list", "--count", "donnees").strip() == "2"
    assert subprocess.run(["git", "-C", str(local), "status", "--porcelain"], capture_output=True, text=True).stdout == ""


def test_un_pictogramme_n_est_pas_une_photo():
    from panade.extractors import ExpoBrute
    assert ExpoBrute("x", image_url="https://m.test/styles/picto_access/Mobilite%20reduite.png").image_url is None
    assert ExpoBrute("x", image_url="https://m.test/affiche.jpg").image_url


def test_des_horaires_expires_sont_remplaces(base):
    base.execute("DELETE FROM horaires WHERE lieu_id = ?", (LIEU,))
    lundi = {"jour_num": 1, "jour": "lundi", "ferme": False, "ouverture": "10:00", "fermeture": "18:00"}
    musees.deposer(base, depot(horaires=[{**lundi, "valide_au": "2026-12-26"}]), AUJ)
    musees.deposer(base, depot(horaires=[{**lundi, "fermeture": "20:00"}]), AUJ)
    compte = lambda: base.execute("SELECT COUNT(*) FROM horaires WHERE lieu_id = ?", (LIEU,)).fetchone()[0]
    assert compte() == 1      # encore valables : on n'y touche pas
    plus_tard = AUJ + timedelta(days=5)
    assert LIEU in {f["lieu_id"] for f in musees.a_completer(base, plus_tard)}
    musees.deposer(base, depot(horaires=[{**lundi, "fermeture": "20:00"}]), plus_tard)
    assert compte() == 2 and LIEU not in {f["lieu_id"] for f in musees.a_completer(base, plus_tard)}
