"use strict";

// Rattache un lieu (nom donné par Que Faire à Paris, une ancienne fiche...) à
// l'un des musées du site. Le site ne montre que les « vrais » musées de sa
// base : un lieu qui n'en est pas un ne doit rien trouver.
//
// On compare les mots significatifs des deux noms (sans « musée », « de »,
// « Paris »...) :
//   - le nom du lieu est contenu dans celui du musée : « L'Institut du Monde
//     Arabe » -> « Musée de l'Institut du monde arabe », « Petit Palais » ->
//     « Petit Palais - Musée des Beaux-Arts de la Ville de Paris » ;
//   - ou le nom du musée est contenu dans celui du lieu, à condition que le
//     lieu se dise musée : « Musée de la Musique - Philharmonie » oui, mais
//     « La Poste Rodier » ne devient pas le musée de la Poste ;
//   - à défaut, le lieu est à moins de 150 m du musée et les deux noms ont
//     un mot en commun (le Palais de Tokyo, voisin du MAM, n'en a aucun).
// Deux musées aussi plausibles l'un que l'autre : on ne choisit pas.

const { toSlug } = require("./slug");

const VIDES = new Set([
  "musee", "musees", "museum", "maison", "centre", "de", "du", "des", "la", "le", "les", "l", "d", "et",
  "a", "au", "aux", "en", "paris", "ville", "national", "nationale", "nationaux", "the", "of",
]);
const SE_DIT_MUSEE = /\b(musee|museum|maison|palais|fondation)\b/;
const RAYON_M = 150;

function mots(nom) {
  return toSlug(nom).split("-").filter((m) => m && !VIDES.has(m));
}

function inclus(petit, grand) {
  return petit.length > 0 && petit.every((m) => grand.includes(m));
}

// Un seul mot court (« art », « vie ») ne suffit pas à reconnaître un lieu.
function assezPrecis(ms) {
  return ms.length >= 2 || (ms.length === 1 && ms[0].length >= 5);
}

function distanceM(a, b) {
  const rad = (x) => (x * Math.PI) / 180;
  const dLat = rad(b.lat - a.lat);
  const dLon = rad(b.lon - a.lon);
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(rad(a.lat)) * Math.cos(rad(b.lat)) * Math.sin(dLon / 2) ** 2;
  return 2 * 6371000 * Math.asin(Math.sqrt(h));
}

function aDesCoordonnees(x) {
  return x && Number.isFinite(Number(x.lat)) && Number.isFinite(Number(x.lon)) && x.lat !== null && x.lon !== null;
}

// lieu : { nom, lat, lon } ; musees : instances ou objets { id, name, lat, lon }.
function trouverMusee(lieu, musees) {
  const nom = lieu && lieu.nom;
  const lieuMots = nom ? mots(nom) : [];
  const seDitMusee = SE_DIT_MUSEE.test(toSlug(nom || "").replace(/-/g, " "));
  const candidats = [];
  for (const m of musees) {
    const museeMots = mots(m.name);
    if (!museeMots.length) continue;
    const communs = lieuMots.filter((x) => museeMots.includes(x)).length;
    let score = 0;
    if (assezPrecis(lieuMots) && inclus(lieuMots, museeMots)) score = 2 + communs;
    else if (seDitMusee && assezPrecis(museeMots) && inclus(museeMots, lieuMots)) score = 2 + communs;
    else if (aDesCoordonnees(lieu) && aDesCoordonnees(m)
      && distanceM({ lat: Number(lieu.lat), lon: Number(lieu.lon) }, { lat: Number(m.lat), lon: Number(m.lon) }) <= RAYON_M
      && lieuMots.some((x) => x.length >= 4 && museeMots.includes(x))) score = 1;
    if (score) candidats.push({ m, score });
  }
  if (!candidats.length) return null;
  candidats.sort((a, b) => b.score - a.score);
  if (candidats.length > 1 && candidats[0].score === candidats[1].score) return null;
  return candidats[0].m;
}

module.exports = { trouverMusee, mots, distanceM };
