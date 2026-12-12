#requires -Version 7.3
[CmdletBinding()]
param(
    [Parameter(Mandatory)][guid]$TenantId,
    [Parameter(Mandatory)][guid]$SubscriptionId,
    [Parameter(Mandatory)][ValidatePattern('^[a-zA-Z][a-zA-Z0-9]+$')][string]$Location,
    # Legacy switches have no effect; resource creation uses existence checks.
    [switch]$ReuseExisting,
    [switch]$Yes
)

Set-PSDebug -Off
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
if (-not (Get-Command az -ErrorAction SilentlyContinue)) { throw 'Azure CLI is required.' }

function New-PrivateDirectory {
    param([string]$Path)
    if ($IsWindows) {
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent().User
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetOwner($identity)
        $acl.SetAccessRuleProtection($true, $false)
        $rule = [Security.AccessControl.FileSystemAccessRule]::new(
            $identity, [Security.AccessControl.FileSystemRights]::FullControl,
            [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit',
            [Security.AccessControl.PropagationFlags]::None, [Security.AccessControl.AccessControlType]::Allow)
        $acl.AddAccessRule($rule)
        $directory = [IO.DirectoryInfo]::new($Path)
        if ($directory.Exists) {
            if (($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw 'The credential directory must not be a symbolic link or junction.'
            }
            $existingAcl = Get-Acl -LiteralPath $Path
            if ($existingAcl.GetOwner([Security.Principal.SecurityIdentifier]) -ne $identity) {
                throw 'You must own the credential directory.'
            }
            $existingAcl.SetAccessRuleProtection($true, $false)
            foreach ($existingRule in @($existingAcl.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier]))) {
                $existingAcl.RemoveAccessRuleSpecific($existingRule)
            }
            $existingAcl.AddAccessRule($rule)
            [IO.FileSystemAclExtensions]::SetAccessControl($directory, $existingAcl)
        } else {
            [IO.FileSystemAclExtensions]::Create($directory, $acl)
        }
    } else {
        $mode = [IO.UnixFileMode]::UserRead -bor [IO.UnixFileMode]::UserWrite -bor [IO.UnixFileMode]::UserExecute
        $null = [IO.Directory]::CreateDirectory($Path, $mode)
        [IO.File]::SetUnixFileMode($Path, $mode)
    }
}

function Invoke-AzJson {
    param([string[]]$Arguments)
    $output = & az @Arguments --only-show-errors --output json
    if ($LASTEXITCODE -ne 0) {
        throw "Azure CLI failed: $($Arguments[0]). Check the error above and your directory/Azure permissions."
    }
    if ($output) { ($output -join "`n") | ConvertFrom-Json }
}

function Write-PrivateJson {
    param([string]$Path, [object]$Value)
    $temporaryPath = "$Path.$([guid]::NewGuid().ToString('N')).tmp"
    try {
        $Value | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $temporaryPath -Encoding utf8NoBOM
        if (-not $IsWindows) {
            [IO.File]::SetUnixFileMode($temporaryPath, [IO.UnixFileMode]::UserRead -bor [IO.UnixFileMode]::UserWrite)
        }
        [IO.File]::Move($temporaryPath, $Path, $true)
    } finally {
        if (Test-Path -LiteralPath $temporaryPath) { Remove-Item -LiteralPath $temporaryPath }
    }
}

function Get-ExactRoleAssignments {
    param([string]$Role)
    $roleId = ($Role -split '/')[-1]
    @(Invoke-AzJson -Arguments @('role', 'assignment', 'list', '--scope', $scope,
        '--assignee-object-id', $groupId, '--fill-principal-name', 'false', '--fill-role-definition-name', 'false')) |
        Where-Object { $_.scope -ieq $scope -and $_.principalId -eq $groupId -and
            ($_.roleDefinitionId -split '/')[-1] -eq $roleId }
}

function Test-RoleAssignmentCondition {
    param([object]$Assignment)
    $condition = $Assignment.PSObject.Properties['condition']
    return $null -ne $condition -and -not [string]::IsNullOrEmpty([string]$condition.Value)
}

$tenant = $TenantId.ToString()
$subscription = $SubscriptionId.ToString()
$Location = $Location.ToLowerInvariant()
$requestFile = $null
$credentialsDir = $null
try {
    $providerNamespaces = @(Get-Content -LiteralPath (Join-Path $PSScriptRoot 'resource-providers.json') -Raw | ConvertFrom-Json)
    $windowsAzureCliFromWsl = $false
    if (-not $IsWindows -and (Get-Command wslpath -ErrorAction SilentlyContinue)) {
        $cliVersion = & az --version
        if ($LASTEXITCODE -ne 0) { throw 'Could not determine the Azure CLI runtime.' }
        $windowsAzureCliFromWsl = ($cliVersion -join "`n") -match '(?m)^Python \(Windows\)'
        if ($windowsAzureCliFromWsl) {
            Write-Host 'Using Windows Azure CLI from WSL; request-file paths will be converted for Windows.'
        }
    }

    $null = Invoke-AzJson -Arguments @('account', 'set', '--subscription', $subscription)
    $account = Invoke-AzJson -Arguments @('account', 'show')
    if ($account.tenantId -ne $tenant -or $account.id -ne $subscription -or
        $account.state -ne 'Enabled' -or $account.user.type -ne 'user') {
        throw 'Sign in as the original trial owner in the specified tenant and subscription.'
    }
    $admin = Invoke-AzJson -Arguments @('ad', 'signed-in-user', 'show')
    $domains = Invoke-AzJson -Arguments @('rest', '--method', 'get', '--url',
        'https://graph.microsoft.com/v1.0/domains?$select=id,isInitial,isVerified')
    $initialDomains = @($domains.value | Where-Object { $_.isInitial -and $_.isVerified })
    if ($initialDomains.Count -ne 1 -or $initialDomains[0].id -notmatch '^[a-zA-Z0-9-]+\.onmicrosoft\.com$') {
        throw 'Expected one verified initial onmicrosoft.com domain.'
    }
    $domain = $initialDomains[0].id
    $regions = @(Invoke-AzJson -Arguments @('account', 'list-locations'))
    if ($Location -notin $regions.name) { throw 'The requested region is not available in this subscription.' }
    $sandboxRoles = @(Invoke-AzJson -Arguments @('role', 'definition', 'list', '--name', 'Container Apps SandboxGroup Data Owner'))
    if ($sandboxRoles.Count -ne 1) { throw 'SandboxGroup Data Owner role is not available.' }
    $sandboxRole = $sandboxRoles[0].id
    $ownerRole = '8e3af657-a8ff-443c-a75c-2fe8c4bcb635'
    $scope = "/subscriptions/$subscription/resourceGroups/hack-rg"

    $groups = @(Invoke-AzJson -Arguments @('ad', 'group', 'list', '--filter', "displayName eq 'Azure Admin'"))
    if ($groups.Count -gt 1) { throw 'Multiple groups named Azure Admin exist. Resolve the ambiguity first.' }
    $groupId = $null
    if ($groups.Count -eq 1) {
        $groupId = $groups[0].id
        $group = Invoke-AzJson -Arguments @('rest', '--method', 'get', '--url',
            "https://graph.microsoft.com/v1.0/groups/${groupId}?`$select=id,securityEnabled,mailEnabled,isAssignableToRole,groupTypes")
        if (-not $group.securityEnabled -or $group.mailEnabled -or
            $group.isAssignableToRole -eq $true -or @($group.groupTypes).Count -ne 0) {
            throw 'Azure Admin must be an assigned-membership security group, not a directory-role-assignable group.'
        }
    }
    $existingUsers = @{}
    $expectedIds = @()
    foreach ($number in 1..5) {
        $nickname = 'hack-user{0:00}' -f $number
        $upn = "$nickname@$domain"
        $users = @(Invoke-AzJson -Arguments @('ad', 'user', 'list', '--filter', "userPrincipalName eq '$upn'"))
        if ($users.Count -gt 1) { throw "Multiple users matched $upn." }
        if ($users.Count -eq 1) {
            $userId = $users[0].id
            $user = Invoke-AzJson -Arguments @('rest', '--method', 'get', '--url',
                "https://graph.microsoft.com/v1.0/users/${userId}?`$select=id,userPrincipalName,userType,accountEnabled,creationType")
            if ($user.userType -ne 'Member' -or -not $user.accountEnabled -or $user.creationType -eq 'Invitation') {
                throw "$upn is not an enabled tenant-local member."
            }
            $existingUsers[$nickname] = $user
            $expectedIds += $user.id
        }
    }
    if ($groupId) {
        $members = @(Invoke-AzJson -Arguments @('ad', 'group', 'member', 'list', '--group', $groupId))
        if (@($members | Where-Object { $_.id -notin $expectedIds }).Count -gt 0) {
            throw 'Azure Admin contains members other than the five intended users. Review membership before granting Owner.'
        }
    }
    $groupExists = Invoke-AzJson -Arguments @('group', 'exists', '--name', 'hack-rg')
    if ($groupExists) {
        $resourceGroup = Invoke-AzJson -Arguments @('group', 'show', '--name', 'hack-rg')
        if ($resourceGroup.location -ne $Location) { throw 'hack-rg exists in a different region. Rerun with its existing region.' }
    }

    Write-Host "Tenant: $tenant; subscription: $subscription; region: $Location"
    Write-Host "Will provision Azure Admin, hack-user01 through hack-user05@$domain, and hack-rg."
    Write-Host "Azure Admin will receive Owner and SandboxGroup Data Owner ONLY on $scope."
    Write-Host 'Checking subscription resource providers. Registration requests will not block setup.'
    $providerRegistrationPending = $false
    foreach ($namespace in $providerNamespaces) {
        $provider = Invoke-AzJson -Arguments @('provider', 'show', '--namespace', $namespace, '--subscription', $subscription)
        if ($provider.registrationState -eq 'Registered') {
            Write-Host "Already registered: $namespace"
            continue
        }
        if ($provider.registrationState -eq 'Registering') {
            $providerRegistrationPending = $true
            Write-Host "Registration already in progress: $namespace; skipping request."
            continue
        }
        Write-Host "Requesting registration for $namespace on subscription $subscription (current state: $($provider.registrationState))..."
        try {
            $null = Invoke-AzJson -Arguments @('provider', 'register', '--namespace', $namespace, '--subscription', $subscription)
        } catch {
            throw "Resource provider $namespace registration failed. Check subscription-level registration permissions and service availability, then rerun. $($_.Exception.Message)"
        }
        $providerRegistrationPending = $true
        Write-Host "Registration requested: $namespace (not waiting for completion)."
    }
    if ($providerRegistrationPending) {
        Write-Host 'Provider registration may still be in progress. Confirm Registered status before deploying services.'
    }

    if ($existingUsers.Count -lt 5) {
        $credentialsRoot = Join-Path $HOME '.hackathon-credentials'
        if ((Test-Path -LiteralPath $credentialsRoot) -and (Get-Item -LiteralPath $credentialsRoot -Force).LinkType) {
            throw 'The credential directory must not be a symbolic link.'
        }
        New-PrivateDirectory -Path $credentialsRoot
        $credentialsDir = Join-Path $credentialsRoot "setup.$([guid]::NewGuid().ToString('N'))"
        New-PrivateDirectory -Path $credentialsDir
        Write-Host "Sensitive credential records: $credentialsDir"
        Write-Host 'Import these files into your approved password manager. Container users: do this before rebuilding. Do not share the whole directory.'
    }

    if (-not $groupId) {
        $group = Invoke-AzJson -Arguments @('ad', 'group', 'create', '--display-name', 'Azure Admin',
            '--mail-nickname', 'AzureAdmin', '--description', 'Hackathon team resource access')
        $groupId = $group.id
    } else {
        Write-Host 'Azure Admin already exists; skipping group creation.'
    }
    $owners = @(Invoke-AzJson -Arguments @('ad', 'group', 'owner', 'list', '--group', $groupId))
    if (@($owners | Where-Object { $_.id -eq $admin.id }).Count -eq 0) {
        $null = Invoke-AzJson -Arguments @('ad', 'group', 'owner', 'add', '--group', $groupId, '--owner-object-id', $admin.id)
    } else {
        Write-Host 'Admin is already a group owner; skipping owner assignment.'
    }

    $expectedIds = @()
    foreach ($number in 1..5) {
        $nickname = 'hack-user{0:00}' -f $number
        $upn = "$nickname@$domain"
        if ($existingUsers.ContainsKey($nickname)) {
            $userId = $existingUsers[$nickname].id
            Write-Host "$upn already exists; skipping user creation. Password unchanged."
        } else {
            $recordPath = Join-Path $credentialsDir "$nickname.json"
            $record = [ordered]@{ tenantId = $tenant; subscriptionId = $subscription; userPrincipalName = $upn }
            $password = 'Aa1!' + [Convert]::ToBase64String([Security.Cryptography.RandomNumberGenerator]::GetBytes(24))
            $requestFile = Join-Path $credentialsDir 'request.json'
            $body = @{
                accountEnabled = $true; displayName = ('Hackathon User {0:00}' -f $number)
                mailNickname = $nickname; userPrincipalName = $upn; userType = 'Member'
                passwordProfile = @{ forceChangePasswordNextSignIn = $true; password = $password }
            }
            Write-PrivateJson -Path $requestFile -Value $body
            # Persist the password before the request, in case the service accepts it but the response is lost.
            $record.initialPassword = $password
            $record.status = 'creation-pending'
            Write-PrivateJson -Path $recordPath -Value $record
            $requestBodyPath = $requestFile
            if ($windowsAzureCliFromWsl) {
                $convertedPath = & wslpath -w $requestFile
                if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace(($convertedPath -join "`n"))) {
                    throw 'Could not convert the request-file path for Windows Azure CLI.'
                }
                $requestBodyPath = ($convertedPath -join "`n").TrimEnd("`r", "`n")
            }
            $user = Invoke-AzJson -Arguments @('rest', '--method', 'post', '--url', 'https://graph.microsoft.com/v1.0/users',
                '--headers', 'Content-Type=application/json', '--body', "@$requestBodyPath")
            $userId = $user.id
            Remove-Item -LiteralPath $requestFile
            $requestFile = $null
            $password = $null
            $body = $null
            $record.id = $userId
            $record.status = 'created'
            Write-PrivateJson -Path $recordPath -Value $record
        }
        $expectedIds += $userId
        $membership = Invoke-AzJson -Arguments @('ad', 'group', 'member', 'check', '--group', $groupId, '--member-id', $userId)
        if (-not $membership.value) {
            $null = Invoke-AzJson -Arguments @('ad', 'group', 'member', 'add', '--group', $groupId, '--member-id', $userId)
        } else {
            Write-Host "$upn is already a group member; skipping membership creation."
        }
        Write-Host "Ready: $upn"
    }

    if (-not $groupExists) {
        $null = Invoke-AzJson -Arguments @('group', 'create', '--name', 'hack-rg', '--location', $Location)
    } else {
        Write-Host 'hack-rg already exists; skipping resource group creation.'
    }
    foreach ($role in @($ownerRole, $sandboxRole)) {
        $roleName = if ($role -eq $ownerRole) { 'Owner' } else { 'Container Apps SandboxGroup Data Owner' }
        $assignments = @(Get-ExactRoleAssignments -Role $role)
        if ($assignments.Count -eq 0) {
            $null = Invoke-AzJson -Arguments @('role', 'assignment', 'create', '--assignee-object-id', $groupId,
                '--assignee-principal-type', 'Group', '--role', $role, '--scope', $scope)
        } elseif ($assignments.Count -ne 1 -or (Test-RoleAssignmentCondition -Assignment $assignments[0])) {
            throw 'An existing role assignment is conditional or ambiguous. Review it before continuing.'
        } else {
            Write-Host "Role assignment $roleName already exists on hack-rg; skipping creation."
        }
    }

    $members = @(Invoke-AzJson -Arguments @('ad', 'group', 'member', 'list', '--group', $groupId))
    $memberIds = @($members | ForEach-Object { $_.id })
    if ($memberIds.Count -ne 5 -or @($expectedIds | Where-Object { $_ -notin $memberIds }).Count -gt 0) {
        throw 'Group membership verification failed. Allow directory changes to propagate and rerun the same command.'
    }
    foreach ($role in @($ownerRole, $sandboxRole)) {
        $assignments = @(Get-ExactRoleAssignments -Role $role)
        if ($assignments.Count -ne 1 -or (Test-RoleAssignmentCondition -Assignment $assignments[0])) {
            throw 'Role assignment verification failed. Allow propagation and rerun the same command.'
        }
    }
    Write-Host "Setup complete. Azure Admin object ID: $groupId"
    if ($credentialsDir) {
        Write-Host "Credentials for newly created users: $credentialsDir"
    } else {
        Write-Host 'No new users were created; no credential files were generated. Existing passwords are unchanged.'
    }
} catch {
    Write-Warning 'Setup stopped. No resources were rolled back. Preserve any credential records and resolve the error before rerunning.'
    throw
} finally {
    if ($requestFile -and (Test-Path -LiteralPath $requestFile)) { Remove-Item -LiteralPath $requestFile }
}
