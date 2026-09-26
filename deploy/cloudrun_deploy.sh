#!/usr/bin/env bash
# Deploys the dashboard to Cloud Run. Run deploy/create_secrets.sh at least
# once before this (or whenever secrets need rotating).
#
# Usage:
#   GCP_PROJECT_ID=your-project KITE_API_KEY=xxxx SERVICE_URL_HINT=... \
#     ./deploy/cloudrun_deploy.sh
#
# First deploy: KITE_REDIRECT_URL can be left pointing at a placeholder -
# after this script prints the assigned *.run.app URL, update
# KITE_REDIRECT_URL below to "<that-url>/kite/callback", register the same
# value in the Kite Connect developer console, and re-run this script.
set -euo pipefail

PROJECT_ID="${GCP_PROJECT_ID:?Set GCP_PROJECT_ID first}"
KITE_API_KEY="${KITE_API_KEY:?Set KITE_API_KEY first}"
KITE_REDIRECT_URL="${KITE_REDIRECT_URL:?Set KITE_REDIRECT_URL first (e.g. https://<service-url>/kite/callback)}"
REGION="${REGION:-asia-south1}"
SERVICE_NAME="${SERVICE_NAME:-nifty-dashboard}"

gcloud run deploy "$SERVICE_NAME" \
  --project "$PROJECT_ID" \
  --source . \
  --region "$REGION" \
  --min-instances=0 \
  --max-instances=1 \
  --memory=256Mi \
  --allow-unauthenticated \
  --set-env-vars "KITE_API_KEY=${KITE_API_KEY},KITE_REDIRECT_URL=${KITE_REDIRECT_URL},GCP_PROJECT_ID=${PROJECT_ID}" \
  --set-secrets "KITE_API_SECRET=kite-api-secret:latest,DASHBOARD_PASSWORD=dashboard-password:latest,SESSION_SECRET=session-secret:latest"

echo
echo "Deployed. If this is the first deploy, note the service URL above,"
echo "set KITE_REDIRECT_URL=<that-url>/kite/callback in both this script's"
echo "env and the Kite Connect developer console, then re-run this script."
