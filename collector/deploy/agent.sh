#!/bin/sh
# Une nuit complète : collecte, tournée du collecteur, relecture, validation, publication.
# Chrome doit être ouvert sur ce Mac, extension connectée. Journal : logs/agent.log.
# --a-la-main : ouvre seulement la tournée du collecteur, pour la suivre à l'écran.
set -u
cd "$(dirname "$0")/../.."
if [ "${1:-}" = "--a-la-main" ]; then exec claude --agent collecteur --chrome "Fais ta tournée."; fi
mkdir -p collector/logs
exec >> collector/logs/agent.log 2>&1
echo "--- $(date -u +%Y-%m-%dT%H:%M:%SZ) début"
agent() {    # chaque agent n'a droit qu'aux commandes panade, à ses fiches et à Chrome
  claude -p "$2" --agent "$1" --chrome \
    --allowedTools "Bash(.venv/bin/panade *)" "Bash(cd collector)" "Read" "Write(collector/data/agent/**)" "Edit(collector/data/agent/**)" "mcp__claude-in-chrome"
}
collector/deploy/run.sh collect || echo "collect : code $?"
agent collecteur "Fais ta tournée. La collecte est déjà faite : commence à a-visiter." || echo "collecteur : code $?"
agent relecteur "Relis les fiches en attente." || echo "relecteur : code $?"
if ! collector/deploy/run.sh validate; then echo "validate en échec : rien n'est publié"; exit 1; fi
if grep -Eq '^(PANADE_PUBLISH_GITHUB=1|PANADE_PUBLISH_TOKEN=.+)' collector/.env 2>/dev/null; then
  collector/deploy/run.sh publish || echo "publish : code $?"
else
  echo "aucun envoi configuré dans collector/.env : rien n'est envoyé au site"
fi
