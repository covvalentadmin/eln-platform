#!/bin/bash
# ================================================================
# ELN Platform — Build & Deploy Dashboard to Azure Static Web App
# Run from Cloud Shell after restore_session.sh
# ================================================================

set -e

echo "=== Build Dashboard ==="
cd ~/eln-dashboard
REACT_APP_API_URL=https://eln-api-covvalent-asfhf0abbvh2bphd.southindia-01.azurewebsites.net \
  npm run build
cp staticwebapp.config.json build/

echo ""
echo "=== Deploy to Static Web App ==="
SWA_TOKEN=$(az staticwebapp secrets list \
  --name eln-dashboard-covvalent \
  --query "properties.apiKey" \
  -o tsv)

npx --yes @azure/static-web-apps-cli@2.0.2 deploy ./build \
  --deployment-token "$SWA_TOKEN" \
  --env production

echo "Dashboard deployed."
