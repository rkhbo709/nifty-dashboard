#!/usr/bin/env bash
# Creates (or adds a new version to) the Secret Manager secrets this app
# needs. Run once per secret, or whenever you want to rotate a value.
#
# Usage:
#   GCP_PROJECT_ID=your-project ./deploy/create_secrets.sh
#
# You'll be prompted to paste each secret value (not passed on the command
# line, so it doesn't end up in shell history).
set -euo pipefail

PROJECT_ID="${GCP_PROJECT_ID:?Set GCP_PROJECT_ID first}"

create_or_add_version () {
  local secret_name="$1"
  local prompt_text="$2"

  if ! gcloud secrets describe "$secret_name" --project "$PROJECT_ID" >/dev/null 2>&1; then
    gcloud secrets create "$secret_name" --project "$PROJECT_ID" --replication-policy=automatic
  fi

  read -r -s -p "$prompt_text: " value
  echo
  printf '%s' "$value" | gcloud secrets versions add "$secret_name" --project "$PROJECT_ID" --data-file=-
}

create_or_add_version "kite-api-secret" "Kite Connect API secret"
create_or_add_version "dashboard-password" "Dashboard site password"
create_or_add_version "session-secret" "Session secret (generate with: python -c \"import secrets; print(secrets.token_hex(32))\")"

echo "Secrets created/updated in project $PROJECT_ID."
