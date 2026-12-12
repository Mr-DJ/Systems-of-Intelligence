#!/usr/bin/env bash
set -euo pipefail
umask 077
script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
test_root=$(mktemp -d "$HOME/.bootstrap-tests.XXXXXXXX")
chmod 700 "$test_root"
trap 'rm -rf -- "$test_root"' EXIT
export HOME="$test_root/home with spaces"
mkdir -p "$HOME"
export MOCK_STATE="$test_root/state.json"
export MOCK_TENANT=aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa
export MOCK_SUBSCRIPTION=bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb
export MOCK_SANDBOX=cccccccc-cccc-4ccc-8ccc-cccccccccccc
export MOCK_WINDOWS_PREFIX='\\wsl.localhost\MockDistro'
MOCK_PROVIDERS=$(jq -c . "$script_dir/resource-providers.json")
export MOCK_PROVIDERS
echo '{"group":null,"users":[],"userCreates":0,"groupCreates":0,"resourceGroupCreates":0,"owners":[],"members":[],"rg":null,"roles":[],"providers":{"Microsoft.Compute":"Registered","Microsoft.App":"Registering"},"providerRegistrations":[],"providerQueries":0,"providerQueryNamespaces":[]}' > "$MOCK_STATE"

option() {
    local name=$1
    shift
    while (( $# )); do
        if [[ $1 == "$name" ]]; then echo "$2"; return; fi
        shift
    done
    echo "Missing mock option: $name" >&2
    return 1
}
update() {
    jq "$@" "$MOCK_STATE" > "$MOCK_STATE.tmp"
    mv "$MOCK_STATE.tmp" "$MOCK_STATE"
}
file_mode() {
    if [[ $(uname -s) == Darwin ]]; then
        stat -f '%Lp' "$1"
    else
        stat -c '%a' "$1"
    fi
}
az() {
    # WSL's Windows CLI can consume all inherited stdin, including a while-loop's input.
    cat >/dev/null
    if [[ ${1:-} == --version ]]; then
        printf 'Python (%s) 3.14.10\n' "${MOCK_AZ_PLATFORM:-Linux}"
        return
    fi
    case "$1 $2 ${3:-}" in
        "account set "* ) ;;
        "account show "* )
            jq -n --arg tenant "${MOCK_TENANT_OVERRIDE:-$MOCK_TENANT}" --arg subscription "$MOCK_SUBSCRIPTION" \
                '{tenantId:$tenant,id:$subscription,state:"Enabled",user:{type:"user"}}' ;;
        "account list-locations "* ) echo '[{"name":"westus3"}]' ;;
        "provider show --namespace" )
            local namespace
            namespace=$(option --namespace "$@")
            [[ $(option --subscription "$@") == "$MOCK_SUBSCRIPTION" ]] || return 1
            jq -e --arg namespace "$namespace" 'index($namespace) != null' <<< "$MOCK_PROVIDERS" >/dev/null || return 1
            update --arg namespace "$namespace" '.providerQueries += 1 | .providerQueryNamespaces += [$namespace]'
            jq --arg namespace "$namespace" '{namespace:$namespace,registrationState:(.providers[$namespace] // "NotRegistered")}' "$MOCK_STATE" ;;
        "provider register --namespace" )
            local namespace
            namespace=$(option --namespace "$@")
            [[ $(option --subscription "$@") == "$MOCK_SUBSCRIPTION" ]] || return 1
            [[ " $* " != *" --wait "* ]] || { echo 'Registration must not wait.' >&2; return 1; }
            jq -e --arg namespace "$namespace" '.providers[$namespace] != "Registered" and .providers[$namespace] != "Registering"' "$MOCK_STATE" >/dev/null || return 1
            update --arg namespace "$namespace" '.providerRegistrations += [$namespace]'
            if [[ ${MOCK_FAILED_PROVIDER:-} == "$namespace" ]]; then
                echo "Simulated registration failure: $namespace" >&2
                return 1
            fi
            update --arg namespace "$namespace" '.providers[$namespace] = "Registering"'
            echo '{}' ;;
        "ad signed-in-user show" ) echo '{"id":"admin"}' ;;
        "role definition list" ) jq -n --arg id "$MOCK_SANDBOX" '[{id:$id}]' ;;
        "ad group list" ) jq '[.group | select(. != null)]' "$MOCK_STATE" ;;
        "ad user list" )
            local filter upn
            filter=$(option --filter "$@"); upn=${filter#*\'}; upn=${upn%\'}
            jq --arg upn "$upn" '[.users[] | select(.userPrincipalName == $upn)]' "$MOCK_STATE" ;;
        "ad group create" )
            jq -e --argjson expected "$MOCK_PROVIDERS" '.providers as $states | all($expected[]; $states[.] == "Registered" or $states[.] == "Registering")' "$MOCK_STATE" >/dev/null || return 1
            update '.groupCreates += 1 | .group = {id:"group",securityEnabled:true,mailEnabled:false,isAssignableToRole:false,groupTypes:[]}'
            jq '.group' "$MOCK_STATE" ;;
        "ad group owner" )
            case "$4" in
                list) jq '[.owners[] | {id:.}]' "$MOCK_STATE" ;;
                add) update --arg id "$(option --owner-object-id "$@")" '.owners += [$id]' ;;
                *) return 1 ;;
            esac ;;
        "ad group member" )
            case "$4" in
                list) jq '[.members[] | {id:.}]' "$MOCK_STATE" ;;
                check) jq --arg id "$(option --member-id "$@")" '{value:(.members | index($id) != null)}' "$MOCK_STATE" ;;
                add) update --arg id "$(option --member-id "$@")" '.members += [$id]' ;;
                *) return 1 ;;
            esac ;;
        "group exists "* ) jq '.rg != null' "$MOCK_STATE" ;;
        "group show "* ) jq '.rg' "$MOCK_STATE" ;;
        "group create "* ) update --arg location "$(option --location "$@")" '.resourceGroupCreates += 1 | .rg = {location:$location}'; echo '{}' ;;
        "role assignment list" ) jq '.roles' "$MOCK_STATE" ;;
        "role assignment create" )
            local role
            [[ $(option --scope "$@") == "/subscriptions/$MOCK_SUBSCRIPTION/resourceGroups/hack-rg" ]] || return 1
            [[ $(option --assignee-object-id "$@") == group ]] || return 1
            role=$(option --role "$@")
            update --arg role "$role" --arg scope "$(option --scope "$@")" \
                '.roles += [{roleDefinitionId:$role,scope:$scope,principalId:"group"}]'
            echo '{}' ;;
        "rest "* )
            local method url
            method=$(option --method "$@"); url=$(option --url "$@")
            if [[ $method == get ]]; then
                case "$url" in
                    *"/domains?"*) echo '{"value":[{"id":"hacktest.onmicrosoft.com","isInitial":true,"isVerified":true}]}' ;;
                    *"/groups/"*) jq '.group' "$MOCK_STATE" ;;
                    *"/users/"*)
                        local id=${url%%\?*}
                        jq --arg id "${id##*/}" '.users[] | select(.id == $id)' "$MOCK_STATE" ;;
                    *) return 1 ;;
                esac
            elif [[ $method == post && $url == https://graph.microsoft.com/v1.0/users ]]; then
                local body user number
                body=$(option --body "$@"); body=${body#@}
                if [[ ${MOCK_AZ_PLATFORM:-Linux} == Windows ]]; then
                    [[ $body == "$MOCK_WINDOWS_PREFIX"* ]] || { echo 'Windows Azure CLI received a Linux request-file path.' >&2; return 1; }
                    body=${body#"$MOCK_WINDOWS_PREFIX"}
                    body=${body//\\//}
                fi
                [[ $(file_mode "$body") == 600 ]] || { echo 'Request file must have mode 600.' >&2; return 1; }
                [[ $(file_mode "$(dirname "$body")") == 700 ]] || { echo 'Credential directory must have mode 700.' >&2; return 1; }
                jq -e '.passwordProfile.forceChangePasswordNextSignIn == true and
                    (.passwordProfile.password | length >= 32)' "$body" >/dev/null || return 1
                number=$(jq '.userCreates + 1' "$MOCK_STATE")
                user=$(jq --arg id "user-$number" '. + {id:$id,creationType:null} | del(.passwordProfile)' "$body")
                update --argjson user "$user" '.userCreates += 1 | .users += [$user]'
                jq -n --arg id "user-$number" '{id:$id}'
            else return 1; fi ;;
        *) echo "Unexpected Azure mock call: $*" >&2; return 1 ;;
    esac
}
wslpath() {
    [[ $1 == -w && ${MOCK_AZ_PLATFORM:-Linux} == Windows ]] ||
        { echo 'Unexpected Windows path conversion for native Linux Azure CLI.' >&2; return 1; }
    printf '%s%s\n' "$MOCK_WINDOWS_PREFIX" "${2//\//\\}"
}
export -f az option update wslpath file_mode

run_script() {
    (
        # Exercise explicit file permissions even when a restrictive umask has no effect.
        builtin umask 000
        umask() { :; }
        export -f umask
        bash "$script_dir/bootstrap-team.sh" "$MOCK_TENANT" "$MOCK_SUBSCRIPTION" westus3 "$@" < /dev/null
    ) > "$test_root/output.log" 2>&1 ||
        { cat "$test_root/output.log"; return 1; }
}
expect_setup_failure() {
    if run_script > "$test_root/expected-failure.log"; then
        echo "Expected setup to reject: $1" >&2; exit 1
    fi
    grep -q "$1" "$test_root/output.log"
}
run_script
jq -e '(.users | length) == 5 and (.members | unique | length) == 5 and
    (.roles | length) == 2 and .owners == ["admin"]' "$MOCK_STATE" >/dev/null
jq -e --argjson expected "$MOCK_PROVIDERS" '.providers as $states |
    all($expected[]; $states[.] == "Registered" or $states[.] == "Registering") and
    ((.providerRegistrations | sort) == (($expected - ["Microsoft.Compute", "Microsoft.App"]) | sort)) and
    .providerQueries == ($expected | length) and
    ((.providerQueryNamespaces | sort) == ($expected | sort))' "$MOCK_STATE" >/dev/null
grep -Fq 'Confirm Registered status before deploying services.' "$test_root/output.log"
records=$(find "$HOME/.hackathon-credentials" -mindepth 1 -maxdepth 1 -type d)
jq -s . "$records"/hack-user*.json > "$test_root/original-records.json"
for file in "$records"/hack-user*.json; do
    jq -er '.initialPassword' "$file" > "$test_root/password.txt"
    if grep -Fqf "$test_root/password.txt" "$test_root/output.log" "$MOCK_STATE"; then
        echo 'Password leaked into output.' >&2; exit 1
    fi
done
pwsh -NoLogo -NoProfile -Command '
    $root = Join-Path $env:HOME ".hackathon-credentials"
    $paths = @(Get-Item -Force $root) + @(Get-ChildItem -Force -Recurse $root)
    foreach ($path in $paths) {
        $expected = if ($path.PSIsContainer) { 448 } else { 384 }
        if ([int][IO.File]::GetUnixFileMode($path.FullName) -ne $expected) { throw "Incorrect permissions: $path" }
    }'
run_script
grep -Fq 'Role assignment Owner already exists on hack-rg' "$test_root/output.log"
grep -Fq 'Role assignment Container Apps SandboxGroup Data Owner already exists on hack-rg' "$test_root/output.log"
jq -e '(.users | length) == 5 and .userCreates == 5 and .groupCreates == 1 and
    .resourceGroupCreates == 1 and (.roles | length) == 2' "$MOCK_STATE" >/dev/null
jq -e --argjson expected "$MOCK_PROVIDERS" '(.providerRegistrations | length) == (($expected | length) - 2)' "$MOCK_STATE" >/dev/null
[[ $(find "$HOME/.hackathon-credentials" -mindepth 1 -maxdepth 1 -type d | wc -l) -eq 1 ]]
run_script --reuse-existing --yes
jq -e '.userCreates == 5 and (.roles | length) == 2' "$MOCK_STATE" >/dev/null
[[ $(find "$HOME/.hackathon-credentials" -mindepth 1 -maxdepth 1 -type d | wc -l) -eq 1 ]]

credential_directory_count=$(find "$HOME/.hackathon-credentials" -mindepth 1 -maxdepth 1 -type d | wc -l)
update '.group.securityEnabled = false'
expect_setup_failure 'assigned-membership security group'
update '.group.securityEnabled = true | .users[0].accountEnabled = false'
expect_setup_failure 'not an enabled tenant-local member'
update '.users[0].accountEnabled = true | .members += ["unexpected-member"]'
expect_setup_failure 'members other than the five intended users'
update '.members -= ["unexpected-member"] | .rg.location = "eastus"'
expect_setup_failure 'different region'
update '.rg.location = "westus3"'
[[ $(find "$HOME/.hackathon-credentials" -mindepth 1 -maxdepth 1 -type d | wc -l) == "$credential_directory_count" ]]
for condition in null '""'; do
    update --argjson condition "$condition" '.roles |= map(. + {condition:$condition})'
    run_script
done
update '.roles[0].condition = "restricted"'
if run_script > "$test_root/conditional.log"; then
    echo 'An existing conditional role assignment was accepted.' >&2; exit 1
fi
grep -q 'conditional or ambiguous' "$test_root/output.log"
update '.roles[0].condition = null'
credential_directory_count=$(find "$HOME/.hackathon-credentials" -mindepth 1 -maxdepth 1 -type d | wc -l)
update '.providers["Microsoft.ContainerService"] = "NotRegistered"'
export MOCK_FAILED_PROVIDER=Microsoft.ContainerService
if run_script > "$test_root/provider-failure.log"; then
    echo 'A provider registration failure was ignored.' >&2; exit 1
fi
grep -q 'Resource provider Microsoft.ContainerService' "$test_root/output.log"
[[ $(find "$HOME/.hackathon-credentials" -mindepth 1 -maxdepth 1 -type d | wc -l) == "$credential_directory_count" ]]
jq -e '(.users | length) == 5 and (.roles | length) == 2' "$MOCK_STATE" >/dev/null
unset MOCK_FAILED_PROVIDER
run_script
jq -e '.providers["Microsoft.ContainerService"] == "Registering"' "$MOCK_STATE" >/dev/null
registration_count=$(jq '.providerRegistrations | length' "$MOCK_STATE")
export MOCK_TENANT_OVERRIDE=dddddddd-dddd-4ddd-8ddd-dddddddddddd
if run_script > "$test_root/tenant-mismatch.log"; then
    echo 'A mismatched tenant was accepted.' >&2; exit 1
fi
unset MOCK_TENANT_OVERRIDE
[[ $(jq '.providerRegistrations | length' "$MOCK_STATE") == "$registration_count" ]]

update '.users |= map(select(.userPrincipalName != "hack-user05@hacktest.onmicrosoft.com")) |
    .members -= ["user-5"] | .owners = [] | .roles = [.roles[0]] | .providers["Microsoft.Network"] = "NotRegistered"'
find "$HOME/.hackathon-credentials" -mindepth 1 -maxdepth 1 -type d | sort > "$test_root/previous-directories.txt"
run_script
jq -e '.userCreates == 6 and (.users | length) == 5 and (.members | unique | length) == 5 and
    .owners == ["admin"] and (.roles | length) == 2 and .groupCreates == 1 and .resourceGroupCreates == 1 and
    .providers["Microsoft.Network"] == "Registering"' "$MOCK_STATE" >/dev/null
repair_records=$(find "$HOME/.hackathon-credentials" -mindepth 1 -maxdepth 1 -type d | sort |
    grep -Fvx -f "$test_root/previous-directories.txt")
jq -es 'length == 1 and .[0].status == "created" and .[0].userPrincipalName == "hack-user05@hacktest.onmicrosoft.com"' \
    "$repair_records"/hack-user*.json >/dev/null
jq -s . "$records"/hack-user*.json | cmp - "$test_root/original-records.json"
echo 'PASS: Create-if-missing checks without flags, no credential output for existing users, missing-setup repair, legacy switches, and unsafe-resource rejection.'
echo 'PASS: Provider subscription scope, non-blocking registration without polling, pending-status reporting, and rerun recovery.'
echo 'PASS: Every provider is checked exactly once even when the CLI consumes stdin.'
echo 'PASS: Missing, null, and empty role conditions accepted; nonempty conditions rejected; no subscription prompt.'
echo 'PASS: Bash local-style setup, explicit private credentials despite an ignored umask, paths with spaces, and friendly role names.'
if [[ ${MOCK_AZ_PLATFORM:-Linux} == Windows ]]; then
    echo 'PASS: WSL with Windows Azure CLI uses converted UNC paths for all five JSON request files.'
fi
