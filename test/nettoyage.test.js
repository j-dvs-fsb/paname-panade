"use strict";

// Nettoyage de la base du site (services/nettoyage.js), rapprochement lieu ->
// musée (lib/museumMatch.js), synchro Que Faire à Paris restreinte aux musées
// et reprise d'une ancienne fiche par le collecteur.

const fs = require("fs");
const os = require("os");
const path = require("path");
const test = require("node:test");
const assert = require("node:assert/strict");

const dossier = fs.mkdtempSync(path.join(os.tmpdir(), "panade-nettoyage-"));
process.env.DATABASE_URL = "sqlite:" + path.join(dossier, "test.sqlite");
delete process.env.DB_HOST;

const { sequelize, Museum, Exposition, Favorite, User } = require("../src/models");
const { runMigrations } = require("../src/services/migrate");
const { trouverMusee } = require("../src/lib/museumMatch");
const nettoyage = require("../src/services/nettoyage");
const { runSync } = require("../src/services/sync");
const { appliquer: appliquerImport } = require("../src/services/collectorImport");

const MUSEES = [
  { id: 1, name: "Petit Palais - Musée des Beaux-Arts de la Ville de Paris", lat: 48.866, lon: 2.3146 },
  { id: 2, name: "Musée de l'Institut du monde arabe", lat: 48.849, lon: 2.3572 },
  { id: 3, name: "Musée de la poste", lat: 48.8425, lon: 2.3165 },
  { id: 4, name: "Musée d'Art Moderne de Paris (MAM)", lat: 48.8643, lon: 2.2976 },
  { id: 5, name: "Musée de la musique", lat: 48.8892, lon: 2.3937 },
];

test("le rapprochement reconnaît les musées de la base et seulement eux", () => {
  const nom = (n, geo = {}) => (trouverMusee({ nom: n, ...geo }, MUSEES) || {}).id || null;
  assert.equal(nom("Petit Palais"), 1);
  assert.equal(nom("L'Institut du Monde Arabe"), 2);
  assert.equal(nom("Musée de la Musique - Philharmonie de Paris"), 5);
  // Un lieu qui contient le nom d'un musée sans se dire musée : ce n'est pas lui.
  assert.equal(nom("La Poste Rodier"), null);
  // Voisin du MAM, aucun mot en commun : pas rattaché malgré la distance.
  assert.equal(nom("Palais de Tokyo", { lat: 48.8642, lon: 2.2967 }), null);
  assert.equal(nom("Galerie Perrotin"), null);
  assert.equal(nom(""), null);
  assert.equal(nom("Art"), null);
});

let musees;
let utilisateur;

test.before(async () => {
  await sequelize.sync();
  await runMigrations();
  musees = {
    pp: await Museum.create({ slug: "petit-palais-musee-des-beaux-arts-de-la-ville-de-paris", name: MUSEES[0].name, lat: MUSEES[0].lat, lon: MUSEES[0].lon }),
    ima: await Museum.create({ slug: "musee-de-l-institut-du-monde-arabe", name: MUSEES[1].name, lat: MUSEES[1].lat, lon: MUSEES[1].lon }),
  };
  utilisateur = await User.create({ email: "visiteuse@example.org", prenom: "Visiteuse" });
});

test.after(async () => {
  await sequelize.close();
  fs.rmSync(dossier, { recursive: true, force: true });
});

let n = 0;
const expo = (champs) => Exposition.create({ slug: `expo-${(n += 1)}`, status: "published", ...champs });

test("le nettoyage masque ce qui n'est pas un musée, rattache le reste et garde les saisies humaines", async () => {
  const galerie = await expo({ title: "Peintures", source: "que-faire-a-paris", venue_name: "Galerie Perrotin", date_end: "2099-01-01" });
  const visite = await expo({ title: "Visite guidée de l'exposition", source: "que-faire-a-paris", museum_id: musees.pp.id, date_end: "2099-01-01" });
  const sansLieu = await expo({ title: "Toutes les expositions gratuites", source: "que-faire-a-paris" });
  const aRattacher = await expo({ title: "Les Mille et Une Nuits", source: "que-faire-a-paris", venue_name: "L'Institut du Monde Arabe", date_end: "2099-01-01" });
  const manuelle = await expo({ title: "Atelier du dimanche", source: "manuel", venue_name: "Ailleurs" });
  const permanente = await expo({ title: "Collections permanentes", source: "permanent", museum_id: musees.pp.id });

  const plan = await nettoyage.planifier();
  assert.deepEqual(plan.rattacher.map((r) => r.id), [aRattacher.id]);
  assert.deepEqual(plan.hors_perimetre.map((r) => r.id).sort(), [galerie.id, visite.id, sansLieu.id].sort());
  assert.equal(await Exposition.count({ where: { status: { [require("sequelize").Op.ne]: "published" } } }), 0,
    "planifier n'écrit rien");

  await nettoyage.appliquer();
  await galerie.reload(); await visite.reload(); await aRattacher.reload(); await manuelle.reload(); await permanente.reload();
  assert.equal(galerie.status, "hors_perimetre");
  assert.match(galerie.hidden_reason, /Galerie Perrotin/);
  assert.equal(visite.status, "hors_perimetre");
  assert.match(visite.hidden_reason, /activité/);
  assert.equal(aRattacher.museum_id, musees.ima.id);
  assert.equal(aRattacher.status, "published");
  assert.equal(manuelle.status, "published");
  assert.equal(permanente.status, "published");

  // Rejouer ne change plus rien.
  assert.deepEqual(nettoyage.resume(await nettoyage.planifier()), { rattachees: 0, hors_perimetre: 0, doublons: 0 });
});

test("une fiche republiée à la main n'est plus jamais masquée", async () => {
  const galerie = await Exposition.findOne({ where: { title: "Peintures" } });
  await galerie.update({ status: "published", hidden_reason: nettoyage.GARDEE });
  assert.equal(nettoyage.resume(await nettoyage.planifier()).hors_perimetre, 0);
});

test("entre deux doublons, on garde la fiche qui a des favoris, puis celle du collecteur", async () => {
  const ancienne = await expo({ title: "Eva Gonzalès", source: "que-faire-a-paris", museum_id: musees.pp.id,
    date_start: "2026-09-15", date_end: "2027-01-24" });
  const recente = await expo({ title: "Eva Gonzalès", source: "scraping", museum_id: musees.pp.id,
    date_start: "2026-09-16", date_end: "2027-01-24" });
  await Favorite.create({ user_id: utilisateur.id, exposition_id: ancienne.id });
  // Même titre, autre édition qui ne recouvre pas : ce n'est pas un doublon.
  const autreEdition = await expo({ title: "Eva Gonzalès", source: "que-faire-a-paris", museum_id: musees.pp.id,
    date_start: "2030-01-01", date_end: "2030-03-01" });

  let plan = await nettoyage.planifier();
  assert.deepEqual(plan.doublons.map((r) => r.id), [recente.id]);
  assert.match(plan.doublons[0].motif, new RegExp(`#${ancienne.id}`));

  const collecteur = await expo({ title: "Eva Gonzalès", source: "collecteur", external_id: "collecteur:99",
    museum_id: musees.pp.id, date_start: "2026-09-15", date_end: "2027-01-24" });
  plan = await nettoyage.planifier();
  const masquees = plan.doublons.map((r) => r.id).sort();
  assert.ok(!masquees.includes(collecteur.id), "la fiche du collecteur n'est jamais le doublon");
  assert.ok(!masquees.includes(autreEdition.id));
  await Exposition.destroy({ where: { id: [ancienne.id, recente.id, autreEdition.id, collecteur.id] } });
  await Favorite.destroy({ where: { exposition_id: ancienne.id } });
});

test("le collecteur reprend l'ancienne fiche Que Faire à Paris au lieu de l'ignorer", async () => {
  const ancienne = await expo({ title: "Fantômes de Paris", source: "que-faire-a-paris", external_id: "qfap-1",
    museum_id: musees.pp.id, price_category: "gratuit_tous", description: "Texte de Que Faire à Paris",
    image_url: "https://example.org/qfap.jpg", date_start: "2026-10-01", date_end: "2027-02-01" });
  await Favorite.create({ user_id: utilisateur.id, exposition_id: ancienne.id });
  const manuelle = await expo({ title: "Saisie de l'admin", source: "manuel", museum_id: musees.pp.id });

  const contenu = {
    version: 1, genere_le: "2026-12-09T07:00:00Z", empreinte: "x",
    lieux: [{
      id: "petit-palais-musee-des-beaux-arts-de-la-ville-de-paris", nom: musees.pp.name,
      expositions: [
        { id: 501, titre: "Fantômes de Paris", portee: "temporaire", date_debut: "2026-10-02", date_fin: "2027-02-01",
          url: "https://www.petitpalais.paris.fr/fantomes",
          gratuite: { categorie: "reduit_26", libelle: "Tarif réduit", prix: 10, plein_tarif: 15 } },
        { id: 502, titre: "Saisie de l'admin", portee: "temporaire", date_fin: "2027-01-01",
          gratuite: { categorie: "gratuit_26", libelle: "Gratuit -26" } },
      ],
    }],
  };
  contenu.compte = { lieux: 1, expositions: 2 };
  const bilan = await appliquerImport(contenu);

  assert.equal(bilan.fiches_reprises.length, 1);
  assert.equal(bilan.doublons_ignores.length, 1, "une saisie de l'admin n'est jamais reprise");
  await ancienne.reload();
  assert.equal(ancienne.external_id, "collecteur:501");
  assert.equal(ancienne.source, "collecteur");
  assert.equal(ancienne.price_category, "reduit_26", "le tarif calculé remplace le « gratuit » de l'agrégateur");
  assert.equal(ancienne.date_start, "2026-10-02");
  assert.equal(ancienne.description, "Texte de Que Faire à Paris", "la description est gardée faute de mieux");
  assert.equal(ancienne.image_url, "https://example.org/qfap.jpg");
  assert.equal(await Favorite.count({ where: { exposition_id: ancienne.id } }), 1, "les favoris suivent");
  await manuelle.reload();
  assert.equal(manuelle.source, "manuel");
  assert.equal(await Exposition.count({ where: { title: "Fantômes de Paris" } }), 1);
});

test("la synchro Que Faire à Paris ne garde que les musées et ne touche pas aux fiches du collecteur", async () => {
  const records = [
    { id: "q-galerie", title: "Expo en galerie", address_name: "Galerie Perrotin", date_end: "2099-01-01" },
    { id: "q-visite", title: "Visite guidée au Petit Palais", address_name: "Petit Palais", date_end: "2099-01-01" },
    { id: "q-nouvelle", title: "Paris 1900", address_name: "Petit Palais - Musée des beaux-arts de la Ville de Paris",
      date_start: "2026-11-01", date_end: "2099-01-01", description: "<p>Une expo</p>" },
    // Même expo que la fiche reprise par le collecteur à l'épreuve précédente.
    { id: "qfap-1", title: "Fantômes de Paris", address_name: "Petit Palais", date_start: "2026-10-01",
      date_end: "2027-02-01", access_type: "obligatoire", address_street: "Avenue Winston Churchill",
      description: "<p>Autre texte</p>" },
  ];
  const fetchOriginal = global.fetch;
  global.fetch = async () => ({ ok: true, json: async () => ({ results: records, total_count: records.length }) });
  try {
    const bilan = await runSync({ limit: 50 });
    assert.equal(bilan.ignored, 2);
    assert.equal(bilan.created, 1);
    assert.equal(bilan.completed, 1);
  } finally {
    global.fetch = fetchOriginal;
  }
  const nouvelle = await Exposition.findOne({ where: { external_id: "q-nouvelle" } });
  assert.equal(nouvelle.museum_id, musees.pp.id);
  assert.equal(await Exposition.count({ where: { external_id: ["q-galerie", "q-visite"] } }), 0);

  const reprise = await Exposition.findOne({ where: { external_id: "collecteur:501" } });
  assert.equal(reprise.price_category, "reduit_26", "le tarif du collecteur n'est pas écrasé");
  assert.equal(reprise.date_start, "2026-10-02");
  assert.equal(reprise.description, "Texte de Que Faire à Paris", "un champ rempli n'est pas écrasé");
  assert.equal(reprise.address, "Avenue Winston Churchill", "un champ vide est complété");
  assert.equal(reprise.reservation, "obligatoire", "une réservation inconnue est complétée");
});
