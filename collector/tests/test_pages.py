from datetime import date, datetime, timezone

import pytest

from panade import collect, db, pages, seed

from conftest import CLASSEUR

LIEU = "musee-d-art-et-d-histoire-du-judaisme"
ENTETE = """<!DOCTYPE html> <html><!--
 Page saved with SingleFile
 url: https://www.mahj.org/fr/programme/l-agenda-du-mahj?f%5B0%5D=x
 saved date: Fri Dec 25 2026 17:03:42 GMT+0100 (heure normale)
-->"""
PAGE = ENTETE + """<body><main><article><a href="https://www.mahj.org/fr/programme/georges-kars-32135"><h2>Georges Kars</h2></a>
<p>Du 15 octobre 2026 au 14 mars 2027</p></article></main></body></html>"""


@pytest.fixture
def base(tmp_path):
    con = db.connect(tmp_path / "a.db")
    db.init_schema(con)
    seed.importer(con, CLASSEUR)
    yield con
    con.close()


def test_page_deposee_lue_sans_toucher_au_reseau(base, tmp_path, faux_client):
    (tmp_path / "Agenda mahJ.html").write_text(PAGE, encoding="utf-8")
    trouvees, remarques = pages.par_lieu(base, tmp_path, date(2026, 12, 26))
    assert list(trouvees) == [LIEU] and remarques == []
    client, reseau = faux_client({})
    (r,) = collect.collecter(base, client, lieux_ids=[LIEU], pages=trouvees,
                             maintenant=lambda: datetime(2026, 12, 26, tzinfo=timezone.utc))
    assert r.statut == "ok" and r.items == 1
    e = base.execute("SELECT * FROM expositions WHERE url LIKE '%kars-32135'").fetchone()
    assert (e["titre"], e["date_debut"], e["date_fin"]) == ("Georges Kars", "2026-10-15", "2027-03-14")
    assert not reseau.vues


def test_page_trop_ancienne_ou_inconnue_signalee(base, tmp_path):
    (tmp_path / "a.html").write_text(PAGE, encoding="utf-8")
    (tmp_path / "b.html").write_text("<html><body>sans adresse</body></html>", encoding="utf-8")
    trouvees, remarques = pages.par_lieu(base, tmp_path, date(2027, 3, 1))
    assert not trouvees and "à renouveler" in remarques[0] and "non reconnu" in remarques[1]
