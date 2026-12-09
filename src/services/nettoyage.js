"use strict";

// Nettoyage de la base du site : il ne garde que les « vrais » musées.
//
// Le site montre les expositions des musées de sa base (une cinquantaine). Le
// reste de ce que l'ancienne synchro « Que Faire à Paris » ou le scraping ont
// laissé (galeries, bibliothèques, centres culturels, visites...) est masqué.
//
// Trois règles, appliquées aux fiches publiées ou en brouillon :
//   1. activité : une fiche d'une source externe dont le titre commence par
//      « Visite », « Atelier », « Concert »... n'est pas une exposition ;
//   2. périmètre : une fiche d'une source externe sans musée est rattachée à
//      son musée si son lieu en est un (lib/museumMatch.js), sinon masquée ;
//   3. doublons : même titre dans le même musée, avec des dates qui se
//      recouvrent. On garde la meilleure fiche : celle du collecteur, puis
//      une saisie de l'admin, puis celle qui a le plus de favoris et de
//      visites. Les autres sont masquées.
//
// Rien n'est supprimé : favoris et visites pointent sur ces fiches. Une fiche
// masquée a le statut « hors_perimetre » ou « doublon » et son motif dans
// `hidden_reason` ; l'admin peut la republier d'un clic. Les collections
// permanentes, les fiches du collecteur et les saisies de l'admin ne sont
// jamais masquées par les règles 1 et 2.
//
// `planifier()` ne modifie rien : il dit ce qui serait fait. `appliquer()`
// fait la même chose dans une seule transaction.

const { Op } = require("sequelize");
const { sequelize, Museum, Exposition, Favorite, Visit } = require("../models");
const { trouverMusee } = require("../lib/museumMatch");
const { toSlug } = require("../lib/slug");

const HORS_PERIMETRE = "hors_perimetre";
const DOUBLON = "doublon";
const PREFIXE_COLLECTEUR = "collecteur:";
// Motif posé quand l'admin republie une fiche masquée : le nettoyage ne la
// masque plus jamais (routes/admin.js).
const GARDEE = "gardée à la main dans l'admin";
const ACTIVITE = new RegExp(
  "^\\W*(visites?\\b|atelier|concert|conf[ée]rence|spectacle|projection|stage\\b|rencontre|lecture\\b|"
  + "colloque|nocturne|soir[ée]e|festival|cours\\b|masterclass|journ[ée]e d'[ée]tude|week-end|concours|"
  + "nuits? de|balade|promenade|parcours\\b|jeu\\b|escape)", "i");

function duCollecteur(e) {
  return (e.external_id || "").startsWith(PREFIXE_COLLECTEUR);
}

// Source externe : ce qu'aucune personne ni le collecteur n'a validé.
function externe(e) {
  if (duCollecteur(e) || e.source === "permanent" || e.source === "manuel") return false;
  return true;
}

function jour(v) {
  return v ? String(v).slice(0, 10) : null;
}

function serecouvrent(a, b) {
  const debutA = jour(a.date_start) || "0000-00-00";
  const finA = jour(a.date_end) || "9999-12-31";
  const debutB = jour(b.date_start) || "0000-00-00";
  const finB = jour(b.date_end) || "9999-12-31";
  return debutA <= finB && debutB <= finA;
}

async function compterAttaches() {
  const compte = new Map();
  for (const modele of [Favorite, Visit]) {
    const lignes = await modele.findAll({
      attributes: ["exposition_id", [sequelize.fn("COUNT", sequelize.col("id")), "n"]],
      group: ["exposition_id"],
      raw: true,
    });
    for (const l of lignes) compte.set(l.exposition_id, (compte.get(l.exposition_id) || 0) + Number(l.n));
  }
  return compte;
}

function rang(e, attaches) {
  return [
    duCollecteur(e) ? 2 : e.source === "manuel" ? 1 : 0,
    attaches.get(e.id) || 0,
    e.status === "published" ? 1 : 0,
    e.date_end ? 1 : 0,
    e.id,
  ];
}

function meilleure(a, b, attaches) {
  const ra = rang(a, attaches);
  const rb = rang(b, attaches);
  for (let i = 0; i < ra.length; i += 1) if (ra[i] !== rb[i]) return ra[i] > rb[i] ? a : b;
  return a;
}

// Ce que ferait le nettoyage, sans rien écrire.
// Renvoie { rattacher: [...], hors_perimetre: [...], doublons: [...] }.
async function planifier() {
  const musees = await Museum.findAll({ attributes: ["id", "name", "lat", "lon"] });
  const nomMusee = new Map(musees.map((m) => [m.id, m.name]));
  const expos = await Exposition.findAll({
    where: { status: { [Op.in]: ["published", "draft"] } },
    order: [["id", "ASC"]],
  });
  const plan = { rattacher: [], hors_perimetre: [], doublons: [] };
  const fiche = (e, plus) => ({
    id: e.id, titre: e.title, source: e.source || "inconnue", lieu: e.venue_name || null,
    statut: e.status, date_debut: jour(e.date_start), date_fin: jour(e.date_end), ...plus,
  });

  const restantes = [];
  for (const e of expos) {
    const gardee = e.hidden_reason === GARDEE;
    if (gardee) {
      if (e.source !== "permanent" && e.museum_id) restantes.push({ e, museeId: e.museum_id });
      continue;
    }
    if (externe(e) && ACTIVITE.test(e.title || "")) {
      plan.hors_perimetre.push(fiche(e, { motif: "activité (visite, atelier...), pas une exposition" }));
      continue;
    }
    let museeId = e.museum_id;
    if (externe(e) && !museeId) {
      const m = trouverMusee({ nom: e.venue_name, lat: e.lat, lon: e.lon }, musees);
      if (!m) {
        const motif = e.venue_name ? `lieu « ${e.venue_name} » hors des musées du site` : "aucun lieu indiqué";
        plan.hors_perimetre.push(fiche(e, { motif }));
        continue;
      }
      museeId = m.id;
      plan.rattacher.push(fiche(e, { musee_id: m.id, musee: m.name }));
    }
    if (e.source !== "permanent" && museeId) restantes.push({ e, museeId });
  }

  const attaches = await compterAttaches();
  const groupes = new Map();
  for (const r of restantes) {
    const cle = `${r.museeId}|${toSlug(r.e.title)}`;
    if (!groupes.has(cle)) groupes.set(cle, []);
    groupes.get(cle).push(r.e);
  }
  for (const groupe of groupes.values()) {
    if (groupe.length < 2) continue;
    const masquees = new Set();
    for (const a of groupe) {
      for (const b of groupe) {
        if (a === b || masquees.has(a.id) || masquees.has(b.id) || !serecouvrent(a, b)) continue;
        let gardee = meilleure(a, b, attaches);
        if (a.hidden_reason === GARDEE && b.hidden_reason !== GARDEE) gardee = a;
        if (b.hidden_reason === GARDEE && a.hidden_reason !== GARDEE) gardee = b;
        const perdue = gardee === a ? b : a;
        if (perdue.hidden_reason === GARDEE) continue;
        masquees.add(perdue.id);
        plan.doublons.push(fiche(perdue, {
          motif: `doublon de « ${gardee.title} » (#${gardee.id})`, gardee_id: gardee.id,
          musee: nomMusee.get(gardee.museum_id || perdue.museum_id) || null,
        }));
      }
    }
  }
  return plan;
}

function resume(plan) {
  return {
    rattachees: plan.rattacher.length,
    hors_perimetre: plan.hors_perimetre.length,
    doublons: plan.doublons.length,
  };
}

// Applique le plan (recalculé au moment d'appliquer) dans une seule transaction.
async function appliquer() {
  const plan = await planifier();
  await sequelize.transaction(async (transaction) => {
    for (const r of plan.rattacher) {
      await Exposition.update({ museum_id: r.musee_id }, { where: { id: r.id }, transaction });
    }
    for (const [liste, statut] of [[plan.hors_perimetre, HORS_PERIMETRE], [plan.doublons, DOUBLON]]) {
      for (const r of liste) {
        await Exposition.update(
          { status: statut, hidden_reason: r.motif.slice(0, 300) },
          { where: { id: r.id }, transaction }
        );
      }
    }
  });
  return plan;
}

module.exports = { planifier, appliquer, resume, ACTIVITE, HORS_PERIMETRE, DOUBLON, GARDEE, MASQUES: [HORS_PERIMETRE, DOUBLON], externe };
