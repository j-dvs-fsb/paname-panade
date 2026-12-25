"use strict";

// Lecture de l'export sur GitHub, et fiches de musées complétées sans écrasement.

const fs = require("fs");
const os = require("os");
const path = require("path");
const test = require("node:test");
const assert = require("node:assert/strict");

const dossier = fs.mkdtempSync(path.join(os.tmpdir(), "panade-pull-"));
process.env.DATABASE_URL = "sqlite:" + path.join(dossier, "test.sqlite");
delete process.env.DB_HOST;

const { sequelize, Museum, CollectorImport } = require("../src/models");
const { empreinte } = require("../src/services/collectorImport");
const { releverUneFois, scheduleCollectorPull } = require("../src/services/collectorPull");

const URL_EXPORT = "https://donnees.test/export.json";
const LIEU = {
  id: "musee-essai", nom: "Musée d'essai", description: "Description du collecteur.", adresse: "1 rue Neuve",
  code_postal: "75003", arrondissement: "Paris 3e", site_url: "https://essai.test/", image_url: "https://essai.test/a.jpg",
};
const signer = (lieu, genere_le) => {
  const c = { version: 1, genere_le, compte: { lieux: 1, expositions: 0 }, lieux: [lieu] };
  return { ...c, empreinte: empreinte(c) };
};

const vraiFetch = global.fetch;
let servi, demandes = [];
test.before(async () => {
  await sequelize.sync();
  await Museum.create({ slug: "musee-essai", name: "Essai", description: "Saisie dans l'admin", address: "" });
  global.fetch = async (url, options) => {
    demandes.push(options.headers["If-None-Match"]);
    return servi();
  };
});
test.after(async () => {
  global.fetch = vraiFetch;
  await sequelize.close();
  fs.rmSync(dossier, { recursive: true, force: true });
});

const json = (c, etag) => () => new Response(JSON.stringify(c), { headers: etag ? { etag } : {} });

test("sans adresse configurée, rien n'est planifié", () => {
  assert.equal(scheduleCollectorPull(null), null);
});

test("un fichier altéré ou une panne ne changent rien", async () => {
  servi = json({ ...signer(LIEU, "2026-12-25T03:00:00Z"), genere_le: "2026-12-26T03:00:00Z" }, '"faux"');
  await assert.rejects(releverUneFois(URL_EXPORT), /empreinte/);
  servi = () => new Response("non", { status: 503 });
  await assert.rejects(releverUneFois(URL_EXPORT), /503/);
  await assert.rejects(releverUneFois("http://donnees.test/export.json"), /https/);
  assert.equal(await CollectorImport.count(), 0);
  assert.equal(demandes.at(-1), undefined);
});

test("l'export complète les champs vides sans toucher à l'admin", async () => {
  servi = json(signer(LIEU, "2026-12-25T03:00:00Z"), '"v1"');
  const r = await releverUneFois(URL_EXPORT);
  assert.equal(r.bilan.fiches_completees, 1);
  const m = await Museum.findOne({ where: { slug: "musee-essai" } });
  assert.equal(m.description, "Saisie dans l'admin");
  assert.equal(m.address, "1 rue Neuve, 75003 Paris");
  assert.equal(m.arrondissement, "Paris 3e");
  assert.equal(m.website, "https://essai.test/");
  assert.equal(m.image_url, "https://essai.test/a.jpg");
});

test("fichier inchangé (304) et export plus ancien ignorés", async () => {
  servi = () => new Response(null, { status: 304 });
  assert.deepEqual(await releverUneFois(URL_EXPORT), { inchange: true });
  assert.equal(demandes.at(-1), '"v1"');
  servi = json(signer({ ...LIEU, nom: "Vieux" }, "2026-12-20T03:00:00Z"));
  assert.deepEqual(await releverUneFois(URL_EXPORT), { plus_ancien: true });
  assert.equal(await CollectorImport.count(), 1);
});

test("une valeur venue du collecteur suit ses mises à jour, une correction de l'admin reste", async () => {
  const m = await Museum.findOne({ where: { slug: "musee-essai" } });
  await m.update({ website: "https://corrige-a-la-main.test/" });
  servi = json(signer({ ...LIEU, adresse: "2 rue Neuve", site_url: "https://nouveau.test/", description: "Autre." }, "2026-12-26T03:00:00Z"));
  await releverUneFois(URL_EXPORT);
  await m.reload();
  assert.equal(m.address, "2 rue Neuve, 75003 Paris");
  assert.equal(m.website, "https://corrige-a-la-main.test/");
  assert.equal(m.description, "Saisie dans l'admin");
});

test("un identifiant coupé à 60 caractères retrouve son musée au lieu d'en créer un double", () => {
  const { trouverMusee } = require("../src/services/collectorImport");
  const musees = [
    { slug: "musee-cernuschi-musee-des-arts-de-l-asie-de-la-ville-de-paris" },
    { slug: "musee-national-de-l-histoire-et-des-cultures-de-l-immigration" },
    { slug: "musee-de-la-marine-nationale" },
  ];
  assert.equal(trouverMusee("musee-cernuschi-musee-des-arts-de-l-asie-de-la-ville-de-pari", musees), musees[0]);
  assert.equal(trouverMusee("musee-national-de-l-histoire-et-des-cultures-de-l-immigratio", musees), musees[1]);
  assert.equal(trouverMusee("musee-de-la-mar", musees), null);
});
