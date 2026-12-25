import json
from datetime import date, datetime, timezone

import pytest
from pydantic import ValidationError

from panade import agent, collect, db, seed, validate
from panade.extractors import ExpoBrute

from conftest import CLASSEUR

LIEU = "musee-d-orsay"
QUAND = datetime(2026, 12, 25, 4, tzinfo=timezone.utc)
FICHE = {"titre": "Mary Cassatt", "url": "https://m.test/cassatt", "date_debut": "2026-10-06", "date_fin": "2027-01-31",
         "preuve_dates": "Du 6 octobre 2026 au 31 janvier 2027", "image_url": "https://m.test/cassatt.jpg"}


@pytest.fixture
def base(tmp_path):
    con = db.connect(tmp_path / "a.db")
    db.init_schema(con)
    seed.importer(con, CLASSEUR)
    con.execute("DELETE FROM expositions WHERE lieu_id = ?", (LIEU,))
    con.commit()
    yield con
    con.close()


def depot(*expos, **visite):
    return agent.Depot.model_validate({"visites": [{"lieu_id": LIEU, "url": "https://m.test/", "expos": list(expos), **visite}]})


def expos(con):
    return [dict(r) for r in con.execute("SELECT * FROM expositions WHERE lieu_id = ?", (LIEU,))]


@pytest.mark.parametrize("iso, preuve, attendu", [
    ("2027-01-31", "Jusqu'au 31 janvier 2027", "agent"),
    ("2026-12-04", "Du 4 au 20 décembre 2026", "agent"),
    ("2027-02-14", "14 FÉVR. 2027", "agent"),
    ("2026-09-29", "29 sep. 2026", "agent"),
    ("2026-08-01", "1er août 2026", "agent"),
    ("2027-01-10", "13 nov. 10 janv.", "texte_fr_annee_deduite"),
    ("2027-10-31", "Jusqu'en octobre 2027", "incertaine"),
    ("2027-03-28", "Jusqu'au 28 avril 2027", None),
    ("2027-03-28", None, None),
])
def test_une_date_doit_etre_prouvee_par_la_page(iso, preuve, attendu):
    assert agent.provenance_date(iso, preuve) == attendu


def test_fiche_sans_preuve_ou_avec_champ_inconnu_refusee():
    for defaut in ({"preuve_dates": None}, {"gratuit": True}, {"date_fin": "31/01/2027"}, {"date_fin": "2026-01-01"}):
        with pytest.raises(ValidationError):
            depot({**FICHE, **defaut})


def test_depot_arrive_en_relecture_meme_apres_validate(base):
    agent.deposer(base, depot(FICHE), maintenant=QUAND)
    validate.valider(base, QUAND.date())
    (e,) = expos(base)
    assert e["etat"] == "en_revue" and e["source"] == "agent" and e["date_fin"] == "2027-01-31"


def test_deux_depots_ne_dupliquent_pas(base):
    agent.deposer(base, depot(FICHE), maintenant=QUAND)
    r = agent.deposer(base, depot({**FICHE, "url": None, "titre": "MARY CASSATT"}), maintenant=QUAND)
    assert len(expos(base)) == 1 and r.resultats[0].nouveaux == 0


def test_correction_humaine_conservee(base):
    agent.deposer(base, depot(FICHE), maintenant=QUAND)
    base.execute("UPDATE expositions SET titre = 'Titre relu', provenance = ? WHERE lieu_id = ?",
                 (json.dumps({"titre": "humain"}), LIEU))
    agent.deposer(base, depot(FICHE), maintenant=QUAND)
    assert expos(base)[0]["titre"] == "Titre relu"


def test_liens_et_photos_verifies(base, faux_client):
    client, _ = faux_client({"https://m.test/cassatt": (404, {}, ""), "https://m.test/cassatt.jpg": "<html>pas une image</html>"},
                            respecter_robots=False)
    r = agent.deposer(base, depot(FICHE), client, maintenant=QUAND)
    e = expos(base)[0]
    assert e["url"] is None and e["image_url"] is None and len(r.remarques) == 3


def test_site_qui_refuse_le_robot_garde_son_lien(base, faux_client):
    client, _ = faux_client({"https://m.test/cassatt": (403, {}, ""), "https://m.test/cassatt.jpg": (200, {"content-type": "image/jpeg"}, "x")},
                            respecter_robots=False)
    agent.deposer(base, depot(FICHE), client, maintenant=QUAND)
    e = expos(base)[0]
    assert e["url"] and e["image_url"]


def test_lieu_inconnu_rien_n_est_ecrit(base):
    d = depot(FICHE)
    d.visites.append(agent.Visite(lieu_id="nulle-part", url="https://m.test/"))
    with pytest.raises(ValueError, match="nulle-part"):
        agent.deposer(base, d, maintenant=QUAND)
    assert expos(base) == []


def test_a_visiter_laisse_reposer_un_lieu_deja_lu(base):
    def ids(jour):
        return {l["lieu_id"] for l in agent.a_visiter(base, jour)}
    assert LIEU in ids(date(2026, 12, 25))
    agent.deposer(base, depot(constat="aucune exposition"), maintenant=QUAND)
    assert LIEU not in ids(date(2026, 12, 26))
    assert LIEU in ids(date(2027, 1, 5))


COMPLETE = {**FICHE, "description": "Une rétrospective de la peintre américaine, figure de l'impressionnisme à Paris."}


def relire(con, **verdict):
    (e,) = expos(con)
    r = agent.Relectures.model_validate({"relectures": [{"id": e["id"], **verdict}]})
    bilan = agent.relire(con, r, aujourdhui=QUAND.date())
    validate.valider(con, QUAND.date())
    return expos(con)[0], bilan


def test_fiche_complete_et_relue_est_publiee_sans_personne(base):
    agent.deposer(base, depot(COMPLETE), maintenant=QUAND)
    assert [f["manque"] for f in agent.a_relire(base, QUAND.date()) if f["lieu_id"] == LIEU] == [[]]
    e, _ = relire(base, verdict="publier")
    assert e["etat"] == "publie" and e["confiance"] == validate.CONFIANCE_RELUE_AGENT and e["gratuite_validee"]
    assert not [f for f in agent.a_relire(base, QUAND.date()) if f["lieu_id"] == LIEU]


@pytest.mark.parametrize("trou, attendu", [
    ({"image_url": None}, "photo"), ({"description": None}, "description"), ({"url": None}, "lien"),
    ({"date_fin": None}, "date de fin"),
])
def test_fiche_incomplete_jamais_publiee_meme_approuvee(base, trou, attendu):
    agent.deposer(base, depot({**COMPLETE, **trou}), maintenant=QUAND)
    e, bilan = relire(base, verdict="publier")
    assert e["etat"] == "en_revue" and attendu in e["motif_revue"] and attendu in bilan[0]


def test_collection_permanente_publiee_sans_dates(base):
    agent.deposer(base, depot({**COMPLETE, "date_debut": None, "date_fin": None, "portee": "permanent"}), maintenant=QUAND)
    e, _ = relire(base, verdict="publier")
    assert e["etat"] == "publie" and e["portee"] == "permanent"


def test_relecteur_corrige_ecarte_et_respecte_l_humain(base):
    agent.deposer(base, depot(COMPLETE), maintenant=QUAND)
    e, _ = relire(base, verdict="publier", titre="Mary Cassatt. L'indépendante")
    assert e["titre"] == "Mary Cassatt. L'indépendante"
    e, _ = relire(base, verdict="ecarter", motif="hors les murs")
    assert e["etat"] == "rejete" and "hors les murs" in e["motif_revue"]
    base.execute("UPDATE expositions SET etat = 'publie', provenance = ? WHERE id = ?", (json.dumps({"relu": "humain"}), e["id"]))
    e, _ = relire(base, verdict="ecarter", motif="non")
    assert e["etat"] == "publie"


def test_verdict_sans_motif_ou_date_sans_preuve_refuse():
    for v in ({"verdict": "attendre"}, {"verdict": "publier", "date_fin": "2027-01-31"}):
        with pytest.raises(ValidationError):
            agent.Relectures.model_validate({"relectures": [{"id": 1, **v}]})


def test_l_extracteur_ne_defait_pas_une_fiche_relue(base):
    agent.deposer(base, depot(COMPLETE), maintenant=QUAND)
    relire(base, verdict="publier", titre="Titre propre")
    lieu = base.execute("SELECT * FROM lieux WHERE id = ?", (LIEU,)).fetchone()

    def passe(**page):
        brute = ExpoBrute(titre="TITRE BRUT", url=FICHE["url"], date_debut="2026-10-06", date_fin="2027-01-31",
                          description="brut", provenance={"titre": "carte", "date_fin": "time"})
        for c, v in page.items():
            setattr(brute, c, v)
        collect._ranger(base, lieu, "orsay", [brute], "2026-12-26", collect.Resultat(LIEU, "ok"))
        return expos(base)[0]

    for _ in range(2):
        e = passe()
        assert (e["titre"], e["etat"]) == ("Titre propre", "publie")
    e = passe(date_fin="2027-02-28")      # la page change : la nouvelle date est prise, le relecteur repasse
    assert e["date_fin"] == "2027-02-28" and e["etat"] == "en_revue" and e["description"] == COMPLETE["description"]
