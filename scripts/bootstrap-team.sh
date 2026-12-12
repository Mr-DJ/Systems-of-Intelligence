#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077

usage() {
    echo "Usage: bash scripts/bootstrap-team.sh <tenant-id> <subscription-id> <region>"
}

fail() { echo "ERROR: $*" >&2; exit 1; }
az_json() { az "$@" --only-show-errors --output json; }

if [[ ${1:-} == --help ]]; then usage; exit 0; fi
[[ $# -ge 3 ]] || { usage >&2; exit 1; }

# Git Bash chmod does not enforce private Windows ACLs; use the sibling implementation.
case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*)
        command -v pwsh >/dev/null || fail "Git Bash requires PowerShell 7.3+ (pwsh) for Windows-safe credential storage."
        command -v cygpath >/dev/null || fail "Git Bash requires cygpath to locate the PowerShell script."
        script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
        powershell_args=(-NoProfile -File "$(cygpath -w "$script_dir/bootstrap-team.ps1")"
            -TenantId "$1" -SubscriptionId "$2" -Location "$3")
        shift 3
        for option in "$@"; do
            case "$option" in
                --reuse-existing) powershell_args+=(-ReuseExisting) ;;
                --yes) powershell_args+=(-Yes) ;;
                *) fail "Unknown option: $option" ;;
            esac
        done
        exec pwsh "${powershell_args[@]}"
        ;;
    Linux|Darwin) ;;
    *) fail "Use Linux, macOS, WSL, or Git Bash on Windows." ;;
esac
(( BASH_VERSINFO[0] >= 4 )) || fail "Bash 4+ is required. On macOS, install a current Bash or use the PowerShell script."

tenant_id=${1,,}
subscription_id=${2,,}
location=${3,,}
shift 3
for option in "$@"; do
    case "$option" in
        --reuse-existing|--yes) : ;;
        *) fail "Unknown option: $option" ;;
    esac
done
guid='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
[[ $tenant_id =~ $guid && $subscription_id =~ $guid ]] || fail "Tenant and subscription IDs must be GUIDs."
[[ $location =~ ^[a-z][a-z0-9]+$ ]] || fail "Use an Azure region name such as westus3."
for tool in az jq openssl; do command -v "$tool" >/dev/null || fail "Required tool is missing: $tool"; done
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
provider_namespace_lines=$(jq -er '.[]' "$script_dir/resource-providers.json")
mapfile -t provider_namespaces <<< "$provider_namespace_lines"

request_file=
credentials_dir=
cleanup() { if [[ -n $request_file ]]; then rm -f -- "$request_file"; fi; }
trap cleanup EXIT
trap 'echo "ERROR: Setup stopped. No resources were rolled back. Preserve any credential records and resolve the error before rerunning." >&2' ERR

windows_azure_cli=false
if command -v wslpath >/dev/null; then
    cli_version=$(az --version)
    if [[ $cli_version == *"Python (Windows)"* ]]; then
        windows_azure_cli=true
        echo "Using Windows Azure CLI from WSL; request-file paths will be converted for Windows."
    fi
fi

az account set --subscription "$subscription_id" --only-show-errors
account=$(az_json account show)
jq -e --arg tenant "$tenant_id" --arg subscription "$subscription_id" \
    '.tenantId == $tenant and .id == $subscription and .state == "Enabled" and .user.type == "user"' \
    <<< "$account" >/dev/null || fail "Sign in as the original trial owner in the specified tenant and subscription."
admin_id=$(az_json ad signed-in-user show | jq -er '.id')
domains=$(az_json rest --method get --url 'https://graph.microsoft.com/v1.0/domains?$select=id,isInitial,isVerified')
domain=$(jq -er '[.value[] | select(.isInitial == true and .isVerified == true)] |
    if length == 1 then .[0].id else error("Expected one verified initial domain") end' <<< "$domains")
[[ $domain =~ ^[A-Za-z0-9-]+\.onmicrosoft\.com$ ]] || fail "Expected an initial onmicrosoft.com domain."
regions=$(az_json account list-locations)
jq -e --arg location "$location" 'any(.[]; .name == $location)' <<< "$regions" >/dev/null ||
    fail "The requested region is not available in this subscription."
sandbox_roles=$(az_json role definition list --name "Container Apps SandboxGroup Data Owner")
sandbox_role=$(jq -er 'if length == 1 then .[0].id else error("SandboxGroup Data Owner role is not available") end' <<< "$sandbox_roles")
owner_role=8e3af657-a8ff-443c-a75c-2fe8c4bcb635
scope="/subscriptions/$subscription_id/resourceGroups/hack-rg"

groups=$(az_json ad group list --filter "displayName eq 'Azure Admin'")
group_count=$(jq 'length' <<< "$groups")
[[ $group_count -le 1 ]] || fail "Multiple groups named Azure Admin exist. Resolve the ambiguity first."
group_id=
if [[ $group_count == 1 ]]; then
    group_id=$(jq -er '.[0].id' <<< "$groups")
    group=$(az_json rest --method get --url "https://graph.microsoft.com/v1.0/groups/$group_id?\$select=id,securityEnabled,mailEnabled,isAssignableToRole,groupTypes")
    jq -e '.securityEnabled == true and .mailEnabled == false and
        (.isAssignableToRole != true) and ((.groupTypes // []) | length == 0)' <<< "$group" >/dev/null ||
        fail "Azure Admin must be an assigned-membership security group, not a directory-role-assignable group."
fi

declare -A existing_users
missing_users=false
expected_ids='[]'
for number in 01 02 03 04 05; do
    nickname="hack-user$number"
    upn="$nickname@$domain"
    users=$(az_json ad user list --filter "userPrincipalName eq '$upn'")
    count=$(jq 'length' <<< "$users")
    [[ $count -le 1 ]] || fail "Multiple users matched $upn."
    if [[ $count == 1 ]]; then
        user_id=$(jq -er '.[0].id' <<< "$users")
        user=$(az_json rest --method get --url "https://graph.microsoft.com/v1.0/users/$user_id?\$select=id,userPrincipalName,userType,accountEnabled,creationType")
        jq -e '.userType == "Member" and .accountEnabled == true and .creationType != "Invitation"' \
            <<< "$user" >/dev/null || fail "$upn is not an enabled tenant-local member."
        existing_users[$nickname]=$user
        expected_ids=$(jq --arg id "$user_id" '. + [$id]' <<< "$expected_ids")
    else
        missing_users=true
    fi
done
if [[ -n $group_id ]]; then
    members=$(az_json ad group member list --group "$group_id")
    jq -e --argjson expected "$expected_ids" 'all(.[]; .id as $id | $expected | index($id) != null)' \
        <<< "$members" >/dev/null || fail "Azure Admin contains members other than the five intended users. Review membership before granting Owner."
fi
group_exists=$(az_json group exists --name hack-rg)
if [[ $group_exists == true ]]; then
    resource_group=$(az_json group show --name hack-rg)
    [[ $(jq -r '.location' <<< "$resource_group") == "$location" ]] ||
        fail "hack-rg exists in a different region. Rerun with its existing region."
fi

echo "Tenant: $tenant_id; subscription: $subscription_id; region: $location"
echo "Will provision Azure Admin, hack-user01 through hack-user05@$domain, and hack-rg."
echo "Azure Admin will receive Owner and SandboxGroup Data Owner ONLY on $scope."
echo "Checking subscription resource providers. Registration requests will not block setup."
provider_registration_pending=false
for namespace in "${provider_namespaces[@]}"; do
    registration_state=$(az_json provider show --namespace "$namespace" --subscription "$subscription_id" | jq -er '.registrationState')
    if [[ $registration_state == Registered ]]; then
        echo "Already registered: $namespace"
        continue
    fi
    if [[ $registration_state == Registering ]]; then
        provider_registration_pending=true
        echo "Registration already in progress: $namespace; skipping request."
        continue
    fi
    echo "Requesting registration for $namespace on subscription $subscription_id (current state: $registration_state)..."
    if ! az_json provider register --namespace "$namespace" --subscription "$subscription_id" >/dev/null; then
        fail "Resource provider $namespace registration failed. Check subscription-level registration permissions and service availability, then rerun."
    fi
    provider_registration_pending=true
    echo "Registration requested: $namespace (not waiting for completion)."
done
if $provider_registration_pending; then
    echo "Provider registration may still be in progress. Confirm Registered status before deploying services."
fi

if $missing_users; then
    credentials_root="$HOME/.hackathon-credentials"
    [[ ! -L $credentials_root ]] || fail "The credential directory must not be a symbolic link."
    mkdir -p -- "$credentials_root"
    [[ -O $credentials_root ]] || fail "You must own the credential directory."
    chmod 700 "$credentials_root"
    credentials_dir=$(mktemp -d "$credentials_root/setup.XXXXXXXX")
    chmod 700 "$credentials_dir"
    echo "Sensitive credential records: $credentials_dir"
    echo "Import these files into your approved password manager. Container users: do this before rebuilding. Do not share the whole directory."
fi

if [[ -z $group_id ]]; then
    group_id=$(az_json ad group create --display-name "Azure Admin" --mail-nickname AzureAdmin \
        --description "Hackathon team resource access" | jq -er '.id')
else
    echo "Azure Admin already exists; skipping group creation."
fi
owners=$(az_json ad group owner list --group "$group_id")
if ! jq -e --arg id "$admin_id" 'any(.[]; .id == $id)' <<< "$owners" >/dev/null; then
    az_json ad group owner add --group "$group_id" --owner-object-id "$admin_id" >/dev/null
else
    echo "Admin is already a group owner; skipping owner assignment."
fi

expected_ids='[]'
for number in 01 02 03 04 05; do
    nickname="hack-user$number"
    upn="$nickname@$domain"
    if [[ -n ${existing_users[$nickname]:-} ]]; then
        user_id=$(jq -er '.id' <<< "${existing_users[$nickname]}")
        echo "$upn already exists; skipping user creation. Password unchanged."
    else
        record="$credentials_dir/$nickname.json"
        : > "$record"
        chmod 600 "$record"
        request_file=$(mktemp "$credentials_dir/request.XXXXXXXX")
        chmod 600 "$request_file"
        openssl rand -base64 24 | jq -Rs --arg upn "$upn" --arg nickname "$nickname" --arg name "Hackathon User $number" \
            '{accountEnabled:true,displayName:$name,mailNickname:$nickname,userPrincipalName:$upn,userType:"Member",
              passwordProfile:{forceChangePasswordNextSignIn:true,password:("Aa1!" + rtrimstr("\n"))}}' > "$request_file"
        # Persist the password before the request, in case the service accepts it but the response is lost.
        jq --arg tenant "$tenant_id" --arg subscription "$subscription_id" \
            '{tenantId:$tenant,subscriptionId:$subscription,userPrincipalName,initialPassword:.passwordProfile.password,status:"creation-pending"}' \
            "$request_file" > "$record"
        request_body_path=$request_file
        if $windows_azure_cli; then
            request_body_path=$(wslpath -w "$request_file")
        fi
        user_id=$(az_json rest --method post --url https://graph.microsoft.com/v1.0/users \
            --headers Content-Type=application/json --body "@$request_body_path" | jq -er '.id')
        rm -f -- "$request_file"
        request_file=
        : > "$record.tmp"
        chmod 600 "$record.tmp"
        jq --arg id "$user_id" '. + {id:$id,status:"created"}' "$record" > "$record.tmp"
        mv -- "$record.tmp" "$record"
    fi
    expected_ids=$(jq --arg id "$user_id" '. + [$id]' <<< "$expected_ids")
    is_member=$(az_json ad group member check --group "$group_id" --member-id "$user_id" | jq -er '.value | tostring')
    if [[ $is_member != true ]]; then
        az_json ad group member add --group "$group_id" --member-id "$user_id" >/dev/null
    else
        echo "$upn is already a group member; skipping membership creation."
    fi
    echo "Ready: $upn"
done

if [[ $group_exists != true ]]; then
    az_json group create --name hack-rg --location "$location" >/dev/null
else
    echo "hack-rg already exists; skipping resource group creation."
fi

ensure_role() {
    local role=$1 role_name=$2 assignments matches count
    assignments=$(az_json role assignment list --scope "$scope" --assignee-object-id "$group_id" \
        --fill-principal-name false --fill-role-definition-name false)
    matches=$(jq --arg scope "$scope" --arg principal "$group_id" --arg role "${role##*/}" \
        '[.[] | select((.scope | ascii_downcase) == ($scope | ascii_downcase) and
          .principalId == $principal and (.roleDefinitionId | split("/")[-1]) == $role)]' <<< "$assignments")
    count=$(jq 'length' <<< "$matches")
    if [[ $count == 0 ]]; then
        az_json role assignment create --assignee-object-id "$group_id" --assignee-principal-type Group \
            --role "$role" --scope "$scope" >/dev/null
    else
        jq -e 'length == 1 and (.[0].condition // "") == ""' <<< "$matches" >/dev/null ||
            fail "An existing role assignment is conditional or ambiguous. Review it before continuing."
        echo "Role assignment $role_name already exists on hack-rg; skipping creation."
    fi
}
ensure_role "$owner_role" "Owner"
ensure_role "$sandbox_role" "Container Apps SandboxGroup Data Owner"

members=$(az_json ad group member list --group "$group_id")
jq -e --argjson expected "$expected_ids" '([.[].id] | sort) == ($expected | sort)' <<< "$members" >/dev/null ||
    fail "Group membership verification failed. Allow directory changes to propagate and rerun the same command."
assignments=$(az_json role assignment list --scope "$scope" --assignee-object-id "$group_id" \
    --fill-principal-name false --fill-role-definition-name false)
for role in "$owner_role" "${sandbox_role##*/}"; do
    jq -e --arg scope "$scope" --arg principal "$group_id" --arg role "$role" \
        'any(.[]; (.scope | ascii_downcase) == ($scope | ascii_downcase) and .principalId == $principal and
          (.roleDefinitionId | split("/")[-1]) == $role and (.condition // "") == "")' <<< "$assignments" >/dev/null ||
        fail "Role assignment verification failed. Allow propagation and rerun the same command."
done
echo "Setup complete. Azure Admin object ID: $group_id"
if [[ -n $credentials_dir ]]; then
    echo "Credentials for newly created users: $credentials_dir"
else
    echo "No new users were created; no credential files were generated. Existing passwords are unchanged."
fi
