<#
 Prepara un tenant QUALSIASI per workiq_tester.py (una volta sola per tenant).
 Va eseguito da un admin del tenant di destinazione (Global Admin per il service principal Work IQ;
 Cloud Application Admin basta per app e consenso). Richiede Azure CLI (az).

   .\setup_tenant.ps1 -Tenant contoso.onmicrosoft.com
   .\setup_tenant.ps1 -Tenant contoso.onmicrosoft.com -MultiTenant   # app riusabile su altri tenant

 Crea: service principal Work IQ, app public client "Work IQ Tester" con permessi delegati
 WorkIQAgent.Ask + WorkIQ.Read (Work IQ) e User.Read (Graph), consenso admin.
 Alla fine scrive workiq_tester.config.json, cosi' basta lanciare: python workiq_tester.py
#>
param(
  [Parameter(Mandatory = $true)][string]$Tenant,
  [string]$Name = "Work IQ Tester",
  [switch]$MultiTenant
)
$ErrorActionPreference = "Stop"
$WORKIQ = "fdcc1f02-fc51-4226-8753-f668596af7f7"
$GRAPH  = "00000003-0000-0000-c000-000000000000"
$SCOPES_WORKIQ = "0b1715fd-f4bf-4c63-b16d-5be31f9847c2=Scope c3c950a1-c6dc-4f63-9765-f363f1fab462=Scope"  # WorkIQAgent.Ask, WorkIQ.Read
$SCOPE_USERREAD = "e1fe6dd8-ba31-4d61-89e7-88639da4683d=Scope"                                          # Graph User.Read

Write-Host "1/6 Login al tenant $Tenant ..."
az login --tenant $Tenant --allow-no-subscriptions --only-show-errors | Out-Null
$tid = az account show --query tenantId -o tsv

Write-Host "2/6 Service principal Work IQ (se esiste gia' va bene)..."
az ad sp create --id $WORKIQ --only-show-errors 2>$null | Out-Null

$audience = if ($MultiTenant) { "AzureADMultipleOrgs" } else { "AzureADMyOrg" }
Write-Host "3/6 App registration '$Name' ($audience)..."
$appId = az ad app list --display-name $Name --query "[0].appId" -o tsv
if (-not $appId) {
  $appId = az ad app create --display-name $Name --sign-in-audience $audience `
           --is-fallback-public-client true --query appId -o tsv
}
az ad app update --id $appId --is-fallback-public-client true `
  --public-client-redirect-uris "http://localhost" "https://login.microsoftonline.com/common/oauth2/nativeclient"
az ad sp create --id $appId --only-show-errors 2>$null | Out-Null

Write-Host "4/6 Permessi delegati..."
az ad app permission add --id $appId --api $WORKIQ --api-permissions $SCOPES_WORKIQ.Split(" ") --only-show-errors
az ad app permission add --id $appId --api $GRAPH  --api-permissions $SCOPE_USERREAD --only-show-errors

Write-Host "5/6 Consenso admin (puo' servire qualche secondo di propagazione)..."
Start-Sleep -Seconds 15
az ad app permission admin-consent --id $appId

Write-Host "6/6 Configurazione per il tester..."
$json = @{ tenant = $tid; client_id = $appId } | ConvertTo-Json
[System.IO.File]::WriteAllText((Join-Path (Get-Location) "workiq_tester.config.json"), $json)  # UTF-8 senza BOM

Write-Host ""
Write-Host "FATTO.  Tenant ID: $tid   Client ID: $appId"
Write-Host "Ricorda: billing policy PAYG collegata a 'Work IQ API' e assegnata all'utente di test (M365 admin center)."
Write-Host "Ora:     python workiq_tester.py"
if ($MultiTenant) {
  Write-Host "Per altri tenant: python workiq_tester.py --client-id $appId --tenant <altro-tenant> --consent-url"
}
