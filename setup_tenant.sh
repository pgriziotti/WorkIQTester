#!/usr/bin/env bash
# Prepara un tenant QUALSIASI per workiq_tester.py (una volta sola per tenant). Richiede Azure CLI.
#   ./setup_tenant.sh contoso.onmicrosoft.com            # app solo per quel tenant
#   ./setup_tenant.sh contoso.onmicrosoft.com --multi    # app multi-tenant, riusabile altrove
set -euo pipefail
TENANT="${1:?Uso: ./setup_tenant.sh <tenant-id-o-dominio> [--multi]}"
NAME="${NAME:-Work IQ Tester}"
AUD="AzureADMyOrg"; [[ "${2:-}" == "--multi" ]] && AUD="AzureADMultipleOrgs"
WORKIQ=fdcc1f02-fc51-4226-8753-f668596af7f7
GRAPH=00000003-0000-0000-c000-000000000000

echo "1/6 Login al tenant $TENANT ..."
az login --tenant "$TENANT" --allow-no-subscriptions --only-show-errors >/dev/null
TID=$(az account show --query tenantId -o tsv)

echo "2/6 Service principal Work IQ (se esiste gia' va bene)..."
az ad sp create --id $WORKIQ --only-show-errors >/dev/null 2>&1 || true

echo "3/6 App registration '$NAME' ($AUD)..."
APP=$(az ad app list --display-name "$NAME" --query "[0].appId" -o tsv)
if [[ -z "$APP" ]]; then
  APP=$(az ad app create --display-name "$NAME" --sign-in-audience $AUD --is-fallback-public-client true --query appId -o tsv)
fi
az ad app update --id "$APP" --is-fallback-public-client true \
  --public-client-redirect-uris "http://localhost" "https://login.microsoftonline.com/common/oauth2/nativeclient"
az ad sp create --id "$APP" --only-show-errors >/dev/null 2>&1 || true

echo "4/6 Permessi delegati (WorkIQAgent.Ask, WorkIQ.Read, Graph User.Read)..."
az ad app permission add --id "$APP" --api $WORKIQ \
  --api-permissions 0b1715fd-f4bf-4c63-b16d-5be31f9847c2=Scope c3c950a1-c6dc-4f63-9765-f363f1fab462=Scope --only-show-errors
az ad app permission add --id "$APP" --api $GRAPH \
  --api-permissions e1fe6dd8-ba31-4d61-89e7-88639da4683d=Scope --only-show-errors

echo "5/6 Consenso admin..."
sleep 15
az ad app permission admin-consent --id "$APP"

echo "6/6 Configurazione per il tester..."
printf '{\n  "tenant": "%s",\n  "client_id": "%s"\n}\n' "$TID" "$APP" > workiq_tester.config.json

echo
echo "FATTO.  Tenant ID: $TID   Client ID: $APP"
echo "Ricorda: billing policy PAYG collegata a 'Work IQ API' e assegnata all'utente di test."
echo "Ora:     python3 workiq_tester.py"
[[ "$AUD" == "AzureADMultipleOrgs" ]] && echo "Altri tenant: python3 workiq_tester.py --client-id $APP --tenant <altro> --consent-url"
