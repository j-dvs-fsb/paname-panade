"use strict";

// Nettoyage de la base du site : ne garder que les vrais musées.
// Usage : npm run nettoyer              (montre ce qui serait fait, n'écrit rien)
//         npm run nettoyer -- --commit  (applique)
// Même chose que la page /admin/nettoyage. Détail des règles : src/services/nettoyage.js.

const { sequelize } = require("../src/models");
const { runMigrations } = require("../src/services/migrate");
const { planifier, appliquer, resume } = require("../src/services/nettoyage");

async function run() {
  const commit = process.argv.includes("--commit");
  await sequelize.authenticate();
  await sequelize.sync();
  await runMigrations();
  const plan = commit ? await appliquer() : await planifier();
  for (const r of plan.rattacher) console.log(`  rattachée   #${r.id} ${r.titre} -> ${r.musee}`);
  for (const r of plan.hors_perimetre) console.log(`  masquée     #${r.id} ${r.titre} (${r.motif})`);
  for (const r of plan.doublons) console.log(`  doublon     #${r.id} ${r.titre} (${r.motif})`);
  const c = resume(plan);
  console.log(`${commit ? "✓ Appliqué" : "Simulation (rien n'est écrit, ajouter --commit)"} : `
    + `${c.rattachees} rattachée(s), ${c.hors_perimetre} hors périmètre, ${c.doublons} doublon(s).`);
  await sequelize.close();
}

run().catch((e) => {
  console.error("✗ Nettoyage échoué :", e);
  process.exit(1);
});
