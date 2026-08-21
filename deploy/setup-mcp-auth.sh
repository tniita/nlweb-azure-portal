#!/usr/bin/env bash
# Configure Microsoft Entra ID authentication on the NLWeb container app so that
# BOTH access paths work:
#   - browsers      -> interactive sign-in (Easy Auth hybrid flow, needs ID tokens)
#   - MCP / REST    -> bearer token for api://<appId> (needs an App ID URI + scope)
#
# Easy Auth only falls back to "redirect or 401" for *unauthenticated* requests,
# so a request carrying a valid bearer token is let through even though its
# User-Agent is not a browser.
#
# Usage: RG=<resource-group> APP=<container-app> ./deploy/setup-mcp-auth.sh
set -euo pipefail

RG="${RG:-rg-nlweb-azres}"
APP="${APP:-nlweb-azres}"
DISPLAY_NAME="${DISPLAY_NAME:-$APP-auth}"
SECRET_NAME="microsoft-provider-authentication-secret"
AZURE_CLI_APP_ID="04b07795-8ddb-461a-bbee-02f9e1bf7b46"

FQDN=$(az containerapp show -n "$APP" -g "$RG" --query properties.configuration.ingress.fqdn -o tsv)
TENANT=$(az account show --query tenantId -o tsv)
SUB=$(az account show --query id -o tsv)
AUTH_URL="https://management.azure.com/subscriptions/$SUB/resourceGroups/$RG/providers/Microsoft.App/containerApps/$APP/authConfigs/current?api-version=2024-03-01"
echo "Container app: https://$FQDN"

APPID=$(az ad app list --display-name "$DISPLAY_NAME" --query "[0].appId" -o tsv)
if [[ -z "$APPID" ]]; then
    APPID=$(az ad app create --display-name "$DISPLAY_NAME" --sign-in-audience AzureADMyOrg --query appId -o tsv)
    az ad sp create --id "$APPID" > /dev/null
    echo "Created app registration $DISPLAY_NAME ($APPID)"
else
    echo "Reusing app registration $DISPLAY_NAME ($APPID)"
fi

# `az ad app create` does not turn on ID token issuance, and Easy Auth's callback
# uses response_type=code+id_token - without this the browser login returns 401.
az ad app update --id "$APPID" \
    --web-redirect-uris "https://$FQDN/.auth/login/aad/callback" \
    --enable-id-token-issuance true

# Clients ask for a token whose audience is api://<appId>, which only exists once
# the App ID URI is set and the app exposes at least one scope.
az ad app update --id "$APPID" --identifier-uris "api://$APPID"

OBJID=$(az ad app show --id "$APPID" --query id -o tsv)
SCOPE_ID=$(az ad app show --id "$APPID" --query "api.oauth2PermissionScopes[?value=='access_as_user'].id | [0]" -o tsv)
if [[ -z "$SCOPE_ID" ]]; then
    SCOPE_ID=$(uuidgen)
    az rest --method PATCH --url "https://graph.microsoft.com/v1.0/applications/$OBJID" \
        --headers "Content-Type=application/json" \
        --body "{\"api\":{\"oauth2PermissionScopes\":[{
            \"id\": \"$SCOPE_ID\",
            \"value\": \"access_as_user\",
            \"type\": \"User\",
            \"isEnabled\": true,
            \"adminConsentDisplayName\": \"Access NLWeb for Azure\",
            \"adminConsentDescription\": \"Query the Azure inventory through NLWeb\",
            \"userConsentDisplayName\": \"Access NLWeb for Azure\",
            \"userConsentDescription\": \"Query the Azure inventory through NLWeb\"
        }]}}" > /dev/null
    echo "Exposed scope access_as_user"
fi

# Easy Auth validates against the v2.0 issuer, but an app defaults to handing out
# v1.0 access tokens (iss = sts.windows.net/...), which it then rejects with 403.
# Pre-authorizing the Azure CLI lets developers grab a token without admin consent.
az rest --method PATCH --url "https://graph.microsoft.com/v1.0/applications/$OBJID" \
    --headers "Content-Type=application/json" \
    --body "{\"api\":{
        \"requestedAccessTokenVersion\": 2,
        \"oauth2PermissionScopes\": $(az ad app show --id "$APPID" --query api.oauth2PermissionScopes -o json | tr -d '\n'),
        \"preAuthorizedApplications\": [{\"appId\": \"$AZURE_CLI_APP_ID\", \"delegatedPermissionIds\": [\"$SCOPE_ID\"]}]
    }}" > /dev/null

SECRET=$(az ad app credential reset --id "$APPID" --append --years 1 --query password -o tsv)
az containerapp secret set -n "$APP" -g "$RG" --secrets "$SECRET_NAME=$SECRET" > /dev/null
unset SECRET

az containerapp auth microsoft update -n "$APP" -g "$RG" \
    --client-id "$APPID" \
    --client-secret-name "$SECRET_NAME" \
    --issuer "https://login.microsoftonline.com/$TENANT/v2.0" \
    --allowed-audiences "api://$APPID" \
    --yes > /dev/null

# `az containerapp auth update --set` mangles list values into quoted strings, so
# the validation block is written through the ARM API instead. authConfigs only
# accepts PUT, hence the read-modify-write.
az rest --method GET --url "$AUTH_URL" -o json > /tmp/nlweb-authconfig.json
python3 - "$APPID" <<'PY'
import json, sys
appid = sys.argv[1]
config = json.load(open("/tmp/nlweb-authconfig.json"))
validation = config["properties"]["identityProviders"]["azureActiveDirectory"]["validation"]
validation["allowedAudiences"] = [f"api://{appid}", appid]
validation["defaultAuthorizationPolicy"] = {
    "allowedApplications": ["04b07795-8ddb-461a-bbee-02f9e1bf7b46", appid]
}
json.dump({"properties": config["properties"]}, open("/tmp/nlweb-authconfig.json", "w"))
PY
az rest --method PUT --url "$AUTH_URL" --headers "Content-Type=application/json" \
    --body @/tmp/nlweb-authconfig.json > /dev/null
rm -f /tmp/nlweb-authconfig.json

az containerapp auth update -n "$APP" -g "$RG" \
    --unauthenticated-client-action RedirectToLoginPage \
    --redirect-provider azureactivedirectory > /dev/null

cat <<EOF

Done.

  Web UI   https://$FQDN/           (Entra ID sign-in)
  MCP      https://$FQDN/mcp        (Authorization: Bearer <token>)

Get a token (use --scope, not --resource: --resource asks for .default, which
needs admin consent):
  az account get-access-token --scope "api://$APPID/access_as_user" --query accessToken -o tsv

Verify (expect 200, and 401 without the header):
  TOKEN=\$(az account get-access-token --scope "api://$APPID/access_as_user" --query accessToken -o tsv)
  curl -s -o /dev/null -w '%{http_code}\\n' -H "Authorization: Bearer \$TOKEN" \\
    -X POST https://$FQDN/mcp -H 'Content-Type: application/json' \\
    -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'

If you get 403 right after changing requestedAccessTokenVersion, the Azure CLI is
still handing out a cached v1 token - wait for it to expire or re-run az login.

.vscode/mcp.json entry:
  "nlweb-azure-cloud": {
    "type": "http",
    "url": "https://$FQDN/mcp",
    "headers": { "Authorization": "Bearer \\\${input:nlwebToken}" }
  }
EOF
