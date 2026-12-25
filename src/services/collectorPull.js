"use strict";

// Le site va lire lui-même l'export du collecteur, publié sur la branche
// « donnees » du dépôt GitHub (collector : `panade publish --github`).
//
// Aucun jeton : le fichier est public, et l'adresse vient de la configuration du
// serveur. Il passe par les mêmes contrôles que POST /api/import (empreinte,
// format, tout ou rien). En cas d'échec, le site garde ce qu'il a.

const config = require("../config");
const { recevoir, ImportRefuse } = require("./collectorImport");
const { CollectorImport } = require("../models");

const UNE_HEURE = 60 * 60 * 1000;
const DELAI = 20000;
const TAILLE_MAX = 20 * 1024 * 1024;

let etag = null; // évite de retélécharger un fichier inchangé
let enCours = null;

async function lire(url) {
  if (new URL(url).protocol !== "https:") throw new Error("PANADE_EXPORT_URL doit être en https");
  const reponse = await fetch(url, {
    headers: { Accept: "application/json", ...(etag ? { "If-None-Match": etag } : {}) },
    signal: AbortSignal.timeout(DELAI),
  });
  if (reponse.status === 304) return null;
  if (!reponse.ok) throw new Error(`HTTP ${reponse.status}`);
  if (Number(reponse.headers.get("content-length") || 0) > TAILLE_MAX) throw new Error("export trop lourd");
  const corps = Buffer.from(await reponse.arrayBuffer());
  if (corps.length > TAILLE_MAX) throw new Error("export trop lourd");
  return { corps, etag: reponse.headers.get("etag") };
}

async function relever(url) {
  const recu = await lire(url);
  if (!recu) return { inchange: true };
  // Un cache peut servir un export plus ancien que celui déjà appliqué : on ne recule pas.
  let genereLe = null;
  try {
    genereLe = JSON.parse(recu.corps.toString("utf8")).genere_le;
  } catch {
    /* recevoir() refusera ce fichier avec le bon message */
  }
  const dernier = await CollectorImport.findOne({ order: [["id", "DESC"]], attributes: ["genere_le"] });
  if (dernier && genereLe && new Date(genereLe) < new Date(dernier.genere_le)) return { plus_ancien: true };
  const resultat = await recevoir(recu.corps);
  etag = recu.etag; // seulement après succès : un échec sera retenté
  return resultat;
}

// Deux relevés ne tournent jamais en même temps.
function releverUneFois(url = config.exportUrl) {
  if (!enCours) enCours = relever(url).finally(() => { enCours = null; });
  return enCours;
}

function scheduleCollectorPull(url = config.exportUrl) {
  if (!url) return null;
  const run = () =>
    releverUneFois(url)
      .then((r) => r.applique && console.log("[collecteur] Export lu sur GitHub et appliqué :", JSON.stringify(r.bilan)))
      .catch((err) => {
        const details = err instanceof ImportRefuse && err.details.length ? ` ${JSON.stringify(err.details.slice(0, 5))}` : "";
        console.error(`[collecteur] Export non repris, le site garde ses données : ${err.message}${details}`);
      });
  run();
  const timer = setInterval(run, UNE_HEURE);
  timer.unref();
  return timer;
}

module.exports = { releverUneFois, scheduleCollectorPull };
