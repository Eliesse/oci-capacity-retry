#!/usr/bin/env bash
# One issue per kind of problem, assigned to the owner: that is what sends the mail.
# While it stays open, a reminder follows once a day instead of every hour.
# The repository is public: say what kind of problem it is, never which resource.
set -euo pipefail

run_url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
lines=""
urgent=""
for code in $CODES; do
  case "$code" in
    charge)           urgent=1; text="Oracle facture quelque chose depuis moins de 3 jours." ;;
    instance-extra)   urgent=1; text="Une VM est en trop, ou plus grosse que le gratuit." ;;
    storage-over)     urgent=1; text="Les disques dépassent le gratuit (200 Go, performance standard). Rien n'a été supprimé." ;;
    backups-over)     urgent=1; text="Plus de 5 sauvegardes de disque. Rien n'a été supprimé." ;;
    stop-failed)      urgent=1; text="Une VM n'a pas pu être arrêtée : à faire à la main." ;;
    quota-missing)    urgent=1; text="Les quotas ont disparu ou changé : Oracle peut de nouveau créer du payant." ;;
    budget-missing)   text="Le budget Oracle ou son alerte a disparu." ;;
    storage-near)     text="Les disques arrivent presque au bout du gratuit (195 Go sur 200)." ;;
    backups-near)     text="4 sauvegardes de disque sur 5 gratuites." ;;
    resource-unknown) text="Une ressource d'un type inattendu existe. Type indiqué dans le journal." ;;
    backup-late)      text="Une sauvegarde quotidienne des VM manque depuis plus de 30 heures." ;;
    check-failed)     text="Une vérification n'a pas pu se faire." ;;
    guard-broken)     text="Le gardien lui-même a planté : plus rien n'est vérifié." ;;
    test)             text="Essai. Aucun problème, rien n'a été arrêté." ;;
    *)                text="$code" ;;
  esac
  lines+="- $text"$'\n'
done

title="${urgent:+URGENT }Oracle : $CODES"
[ "$CODES" = test ] && title="Essai du gardien Oracle"
body="@$OWNER

$lines
VM arrêtées par ce passage : $STOPPED

À faire :
1. Ouvrir la console Oracle, Billing & Cost Management, Cost Analysis.
2. Supprimer ou arrêter ce qui n'est pas Always Free.
3. Fermer cette alerte.

Journal : $run_url"

number=$(gh issue list --repo "$GITHUB_REPOSITORY" --state open --limit 100 --json number,title,updatedAt \
  | jq -r --arg title "$title" 'map(select(.title == $title)) | first | if . then "\(.number) \(now - (.updatedAt | fromdate) | floor)" else "" end')
if [ -z "$number" ]; then
  gh issue create --repo "$GITHUB_REPOSITORY" --assignee "$OWNER" --title "$title" --body "$body"
elif [ "${number#* }" -gt 86400 ] || [ "$STOPPED" != 0 ]; then
  gh issue comment "${number% *}" --repo "$GITHUB_REPOSITORY" --body "$body"
else
  echo "Already reported less than a day ago"
fi
