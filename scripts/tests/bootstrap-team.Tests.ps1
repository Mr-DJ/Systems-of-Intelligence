#requires -Version 7.3
param([switch]$SimulateWindowsCli)

$ErrorActionPreference = 'Stop'
$scriptPath = Join-Path $PSScriptRoot '..\bootstrap-team.ps1'
$originalHome = $HOME
$testRoot = Join-Path $originalHome ".bootstrap tests $([guid]::NewGuid().ToString('N'))"
$null = New-Item -ItemType Directory -Path $testRoot
Set-Variable -Name HOME -Value $testRoot -Scope Script -Force
$tenant = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
$mockTenantId = $tenant
$subscription = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
$sandboxRole = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc'
$state = @{ group = $null; users = @(); members = @(); owners = @(); roles = @(); resourceGroup = $null
    creates = 0; groupCreates = 0; resourceGroupCreates = 0; pathConversions = 0
    providers = @{ 'Microsoft.Compute' = 'Registered'; 'Microsoft.App' = 'Registering' }
    providerRegistrations = @(); providerQueries = 0; failedProvider = $null }
$windowsPathPrefix = '\\wsl.localhost\MockDistro'
$expectedProviders = @(
    'Microsoft.App', 'Microsoft.ContainerRegistry', 'Microsoft.DBforPostgreSQL', 'Microsoft.DocumentDB',
    'Microsoft.Storage', 'Microsoft.OperationalInsights', 'Microsoft.Compute', 'Microsoft.Network',
    'Microsoft.Kubernetes', 'Microsoft.CognitiveServices', 'Microsoft.ContainerService', 'Microsoft.ManagedIdentity',
    'Microsoft.Insights', 'Microsoft.Monitor', 'Microsoft.AlertsManagement', 'Microsoft.OperationsManagement',
    'Microsoft.PolicyInsights'
)

function Assert-True {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw $Message }
}

function Read-Host { throw 'The setup script must not prompt for an already supplied subscription ID.' }

function Assert-SetupFails {
    param([string]$ExpectedMessage)
    $rejected = $false
    try {
        $null = & $scriptPath -TenantId $tenant -SubscriptionId $subscription -Location westus3 6>&1 3>$null
    } catch {
        if ($_.Exception.Message -notlike "*$ExpectedMessage*") { throw }
        $rejected = $true
    }
    Assert-True $rejected "Expected setup to reject: $ExpectedMessage"
}

if (-not $IsWindows) {
    function wslpath {
        $option = $args[0]
        $path = $args[1]
        Assert-True ($option -eq '-w' -and $SimulateWindowsCli) 'Unexpected Windows path conversion for native Linux Azure CLI.'
        $global:LASTEXITCODE = 0
        $state.pathConversions++
        return $windowsPathPrefix + $path.Replace('/', '\')
    }
}

function Assert-PrivatePath {
    param([string]$Path, [switch]$Directory)
    if ($IsWindows) {
        $acl = Get-Acl -LiteralPath $Path
        $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
        $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
        Assert-True ($rules.Count -gt 0) "Missing credential ACL: $Path"
        foreach ($rule in $rules) {
            Assert-True ($rule.IdentityReference -eq $sid -and $rule.AccessControlType -eq 'Allow') "Unexpected credential ACL: $Path"
        }
        if ($Directory) { Assert-True $acl.AreAccessRulesProtected "Directory inherits external permissions: $Path" }
    } else {
        $mode = [IO.File]::GetUnixFileMode($Path)
        $expected = [IO.UnixFileMode]::UserRead -bor [IO.UnixFileMode]::UserWrite
        if ($Directory) { $expected = $expected -bor [IO.UnixFileMode]::UserExecute }
        Assert-True ($mode -eq $expected) "Unexpected credential mode: $Path"
    }
}

# All Azure operations are mocked. These tests never use the installed Azure CLI or sign-in.
function az {
    $a = $args
    $global:LASTEXITCODE = 0
    if ($a[0] -eq '--version') {
        if ($SimulateWindowsCli) { 'Python (Windows) 3.14.10' } else { 'Python (Linux) 3.14.10' }
        return
    }
    function Value([string]$Name) { $a[[Array]::IndexOf($a, $Name) + 1] }
    $result = switch (($a | Select-Object -First 3) -join ' ') {
        'account set --subscription' { break }
        'account show --only-show-errors' {
            @{ tenantId = $mockTenantId; id = $subscription; state = 'Enabled'; user = @{ type = 'user' } }; break
        }
        'ad signed-in-user show' { @{ id = 'admin' }; break }
        'account list-locations --only-show-errors' { ,@(@{ name = 'westus3' }); break }
        'provider show --namespace' {
            $namespace = Value '--namespace'
            Assert-True ((Value '--subscription') -eq $subscription) 'Provider status queried on the wrong subscription.'
            Assert-True ($namespace -in $expectedProviders) 'Unexpected resource provider.'
            $state.providerQueries++
            $registrationState = if ($state.providers.ContainsKey($namespace)) { $state.providers[$namespace] } else { 'NotRegistered' }
            @{ namespace = $namespace; registrationState = $registrationState }; break
        }
        'provider register --namespace' {
            $namespace = Value '--namespace'
            Assert-True ((Value '--subscription') -eq $subscription) 'Provider registered on the wrong subscription.'
            Assert-True ('--wait' -notin $a) 'Provider registration must not wait for completion.'
            Assert-True ($namespace -in $expectedProviders) 'Unexpected resource provider.'
            Assert-True ($state.providers[$namespace] -notin @('Registered', 'Registering')) 'An existing or in-progress registration was submitted again.'
            $state.providerRegistrations += $namespace
            if ($state.failedProvider -eq $namespace) {
                $global:LASTEXITCODE = 1
                return
            }
            $state.providers[$namespace] = 'Registering'
            break
        }
        'role definition list' { ,@(@{ id = $sandboxRole }); break }
        'ad group list' { ,@($state.group | Where-Object { $null -ne $_ }); break }
        'ad user list' {
            $upn = (Value '--filter').Split("'")[1]
            ,@($state.users | Where-Object userPrincipalName -EQ $upn); break
        }
        'group exists --name' { $null -ne $state.resourceGroup; break }
        'group show --name' { $state.resourceGroup; break }
        'group create --name' {
            $state.resourceGroupCreates++
            $state.resourceGroup = @{ location = Value '--location' }
            $state.resourceGroup; break
        }
        'ad group create' {
            Assert-True (@($expectedProviders | Where-Object { $state.providers[$_] -notin @('Registered', 'Registering') }).Count -eq 0) 'Group created before provider registration was requested.'
            $state.groupCreates++
            $state.group = @{ id = 'group'; securityEnabled = $true; mailEnabled = $false
                isAssignableToRole = $false; groupTypes = @() }
            $state.group; break
        }
        'ad group owner' {
            switch ($a[3]) {
                'list' { ,@($state.owners | ForEach-Object { @{ id = $_ } }) }
                'add' { $state.owners += Value '--owner-object-id' }
                default { throw 'Unexpected owner operation.' }
            }; break
        }
        'ad group member' {
            switch ($a[3]) {
                'list' { ,@($state.members | ForEach-Object { @{ id = $_ } }) }
                'check' { @{ value = (Value '--member-id') -in $state.members } }
                'add' { $state.members += Value '--member-id' }
                default { throw 'Unexpected membership operation.' }
            }; break
        }
        'role assignment list' { ,@($state.roles); break }
        'role assignment create' {
            Assert-True ((Value '--scope') -eq "/subscriptions/$subscription/resourceGroups/hack-rg") 'Incorrect role scope.'
            Assert-True ((Value '--assignee-object-id') -eq 'group') 'Incorrect role assignee.'
            Assert-True ($state.members.Count -eq 5 -and $null -ne $state.resourceGroup) 'Role created before prerequisites.'
            $state.roles += @{ roleDefinitionId = Value '--role'; scope = Value '--scope'; principalId = 'group' }
            break
        }
        'rest --method get' {
            $url = Value '--url'
            if ($url -like '*/domains?*') {
                @{ value = @(@{ id = 'hacktest.onmicrosoft.com'; isInitial = $true; isVerified = $true }) }
            } elseif ($url -like '*/groups/*') {
                $state.group
            } elseif ($url -like '*/users/*') {
                $id = ($url.Split('?')[0] -split '/')[-1]
                $state.users | Where-Object id -EQ $id
            } else { throw "Unexpected URL: $url" }
            break
        }
        'rest --method post' {
            $requestPath = (Value '--body').Substring(1)
            if ($SimulateWindowsCli -and -not $IsWindows) {
                Assert-True ($requestPath.StartsWith($windowsPathPrefix)) 'Windows Azure CLI received a Linux request-file path.'
                $requestPath = $requestPath.Substring($windowsPathPrefix.Length).Replace('\', '/')
            }
            Assert-PrivatePath -Path $requestPath
            Assert-PrivatePath -Path (Split-Path $requestPath) -Directory
            $body = Get-Content -LiteralPath $requestPath -Raw | ConvertFrom-Json
            Assert-True $body.passwordProfile.forceChangePasswordNextSignIn 'Password change was not required.'
            Assert-True ($body.passwordProfile.password.Length -ge 32) 'Password is too short.'
            Assert-True ($body.userType -eq 'Member') 'Incorrect user type.'
            $state.creates++
            $user = @{ id = "user-$($state.creates)"; userPrincipalName = $body.userPrincipalName
                userType = 'Member'; accountEnabled = $true; creationType = $null }
            $state.users += $user
            $user; break
        }
        default { throw "Unexpected Azure CLI call: $($a -join ' ')" }
    }
    if ($null -ne $result) { ConvertTo-Json -InputObject $result -Depth 10 -Compress }
}

try {
    $manifestPath = Join-Path (Split-Path $scriptPath) 'resource-providers.json'
    $manifestProviders = @(Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json)
    Assert-True ($manifestProviders.Count -eq $expectedProviders.Count -and
        @(Compare-Object $expectedProviders $manifestProviders).Count -eq 0) 'Provider manifest does not match the requested services and AKS dependencies.'
    $output = & $scriptPath -TenantId $tenant -SubscriptionId $subscription -Location westus3 6>&1 | Out-String
    Assert-True ($state.users.Count -eq 5 -and $state.members.Count -eq 5 -and $state.roles.Count -eq 2) 'Provisioning was incomplete.'
    $expectedRegistrations = @($expectedProviders | Where-Object { $_ -notin @('Microsoft.Compute', 'Microsoft.App') })
    Assert-True ($state.providerRegistrations.Count -eq $expectedRegistrations.Count -and
        @(Compare-Object $expectedRegistrations $state.providerRegistrations).Count -eq 0) 'Expected providers were not registered exactly once.'
    Assert-True (@($expectedProviders | Where-Object { $state.providers[$_] -notin @('Registered', 'Registering') }).Count -eq 0) 'Not all provider registrations were requested.'
    Assert-True ($state.providerQueries -eq $expectedProviders.Count) 'Setup polled provider registration instead of continuing.'
    Assert-True ($output.Contains('Confirm Registered status before deploying services.')) 'Pending provider registrations were not reported.'
    $root = Join-Path $HOME '.hackathon-credentials'
    Assert-PrivatePath -Path $root -Directory
    $directories = @(Get-ChildItem -LiteralPath $root -Directory)
    Assert-True ($directories.Count -eq 1) 'Expected one credential directory.'
    Assert-PrivatePath -Path $directories[0].FullName -Directory
    $files = @(Get-ChildItem -LiteralPath $directories[0].FullName -File)
    Assert-True ($files.Count -eq 5) 'Expected five credential files and no request files.'
    $originalRecords = @{}
    $passwords = foreach ($file in $files) {
        Assert-PrivatePath -Path $file.FullName
        $originalRecords[$file.FullName] = Get-Content -LiteralPath $file.FullName -Raw
        $record = $originalRecords[$file.FullName] | ConvertFrom-Json
        Assert-True (-not $output.Contains($record.initialPassword)) 'Password leaked into output.'
        $record.initialPassword
    }
    Assert-True (@($passwords | Select-Object -Unique).Count -eq 5) 'Passwords were not unique.'
    $expectedConversions = if ($SimulateWindowsCli -and -not $IsWindows) { 5 } else { 0 }
    Assert-True ($state.pathConversions -eq $expectedConversions) 'Incorrect number of request-file path conversions.'

    $rerunOutput = & $scriptPath -TenantId $tenant -SubscriptionId $subscription -Location westus3 6>&1 | Out-String
    Assert-True ($rerunOutput.Contains('Role assignment Owner already exists on hack-rg') -and
        $rerunOutput.Contains('Role assignment Container Apps SandboxGroup Data Owner already exists on hack-rg')) 'Role assignment messages must use friendly names.'
    Assert-True ($state.creates -eq 5 -and $state.roles.Count -eq 2) 'Rerun recreated users or assignments.'
    Assert-True ($state.groupCreates -eq 1 -and $state.resourceGroupCreates -eq 1) 'Rerun recreated the group or resource group.'
    Assert-True ($state.providerRegistrations.Count -eq $expectedRegistrations.Count) 'Rerun resubmitted completed or in-progress registrations.'
    Assert-True (@(Get-ChildItem -LiteralPath $root -Directory).Count -eq 1) 'Completed rerun created another credential directory.'
    $null = & $scriptPath -TenantId $tenant -SubscriptionId $subscription -Location westus3 -ReuseExisting -Yes 6>&1
    Assert-True ($state.creates -eq 5 -and $state.roles.Count -eq 2) 'Legacy compatibility switches changed automatic reuse.'
    Assert-True (@(Get-ChildItem -LiteralPath $root -Directory).Count -eq 1) 'Legacy switches caused credential file generation for existing users.'

    $credentialDirectoryCount = @(Get-ChildItem -LiteralPath $root -Directory).Count
    $state.group.securityEnabled = $false
    Assert-SetupFails 'assigned-membership security group'
    $state.group.securityEnabled = $true
    $state.users[0].accountEnabled = $false
    Assert-SetupFails 'not an enabled tenant-local member'
    $state.users[0].accountEnabled = $true
    $state.members += 'unexpected-member'
    Assert-SetupFails 'members other than the five intended users'
    $state.members = @($state.members | Where-Object { $_ -ne 'unexpected-member' })
    $state.resourceGroup.location = 'eastus'
    Assert-SetupFails 'different region'
    $state.resourceGroup.location = 'westus3'
    Assert-True (@(Get-ChildItem -LiteralPath $root -Directory).Count -eq $credentialDirectoryCount) 'Unsafe existing resources were adopted.'
    foreach ($condition in @($null, '')) {
        foreach ($role in $state.roles) { $role.condition = $condition }
        $null = & $scriptPath -TenantId $tenant -SubscriptionId $subscription -Location westus3 6>&1
        Assert-True ($state.creates -eq 5 -and $state.roles.Count -eq 2) 'Unconditional assignments were recreated.'
    }
    $state.roles[0].condition = 'restricted'
    $rejected = $false
    try {
        $null = & $scriptPath -TenantId $tenant -SubscriptionId $subscription -Location westus3 6>&1 3>$null
    } catch {
        if ($_.Exception.Message -notlike '*conditional or ambiguous*') { throw }
        $rejected = $true
    }
    Assert-True $rejected 'An existing conditional role assignment was accepted.'
    $state.roles[0].condition = $null
    $credentialDirectoryCount = @(Get-ChildItem -LiteralPath $root -Directory).Count
    $failingProvider = 'Microsoft.ContainerService'
    $state.providers[$failingProvider] = 'NotRegistered'
    $state.failedProvider = $failingProvider
    $rejected = $false
    try {
        $null = & $scriptPath -TenantId $tenant -SubscriptionId $subscription -Location westus3 6>&1 3>$null
    } catch {
        if ($_.Exception.Message -notlike "*Resource provider $failingProvider*") { throw }
        $rejected = $true
    }
    Assert-True $rejected 'Provider command failure was not surfaced.'
    Assert-True (@(Get-ChildItem -LiteralPath $root -Directory).Count -eq $credentialDirectoryCount) 'Credentials created after failed provider registration.'
    Assert-True ($state.creates -eq 5 -and $state.roles.Count -eq 2) 'Provisioning continued after failed provider registration.'
    $state.failedProvider = $null
    $null = & $scriptPath -TenantId $tenant -SubscriptionId $subscription -Location westus3 6>&1
    Assert-True ($state.providers[$failingProvider] -eq 'Registering') 'Provider registration request did not recover on rerun.'
    $registrationCount = $state.providerRegistrations.Count
    $rejected = $false
    try {
        $null = & $scriptPath -TenantId 'dddddddd-dddd-4ddd-8ddd-dddddddddddd' -SubscriptionId $subscription -Location westus3 6>&1 3>$null
    } catch {
        if ($_.Exception.Message -notlike '*specified tenant and subscription*') { throw }
        $rejected = $true
    }
    Assert-True ($rejected -and $state.providerRegistrations.Count -eq $registrationCount) 'Provider registration ran with a mismatched tenant.'

    $missingUser = $state.users | Where-Object userPrincipalName -EQ 'hack-user05@hacktest.onmicrosoft.com'
    $state.users = @($state.users | Where-Object id -NE $missingUser.id)
    $state.members = @($state.members | Where-Object { $_ -ne $missingUser.id })
    $state.owners = @()
    $state.roles = @($state.roles | Select-Object -First 1)
    $state.providers['Microsoft.Network'] = 'NotRegistered'
    $previousDirectories = @(Get-ChildItem -LiteralPath $root -Directory).FullName
    $null = & $scriptPath -TenantId $tenant -SubscriptionId $subscription -Location westus3 6>&1
    Assert-True ($state.creates -eq 6 -and $state.users.Count -eq 5 -and $state.members.Count -eq 5 -and
        $state.owners.Count -eq 1 -and $state.roles.Count -eq 2 -and $state.groupCreates -eq 1 -and
        $state.resourceGroupCreates -eq 1) 'Rerun did not repair only the missing setup.'
    Assert-True ($state.providers['Microsoft.Network'] -eq 'Registering') 'Rerun did not request the missing provider registration.'
    $repairDirectory = Get-ChildItem -LiteralPath $root -Directory | Where-Object { $_.FullName -notin $previousDirectories }
    $repairRecords = @(Get-ChildItem -LiteralPath $repairDirectory.FullName -File |
        ForEach-Object { Get-Content -LiteralPath $_.FullName -Raw | ConvertFrom-Json })
    Assert-True ($repairRecords.Count -eq 1 -and $repairRecords[0].status -eq 'created' -and
        $repairRecords[0].userPrincipalName -eq $missingUser.userPrincipalName) 'Repair generated credentials for an existing user.'
    foreach ($file in $files) {
        Assert-True ((Get-Content -LiteralPath $file.FullName -Raw) -ceq $originalRecords[$file.FullName]) 'Original credential records were overwritten.'
    }
    Write-Host 'PASS: Create-if-missing checks without flags, no credential output for existing users, missing-setup repair, legacy switches, and unsafe-resource rejection.'
    Write-Host 'PASS: All requested providers and AKS dependencies, correct subscription, non-blocking registration without polling, pending-status reporting, and rerun recovery.'
    Write-Host 'PASS: Missing, null, and empty role conditions accepted; nonempty conditions rejected; no subscription prompt.'
    Write-Host "PASS: PowerShell on $([Runtime.InteropServices.RuntimeInformation]::OSDescription): fresh setup, private credentials, paths with spaces, and reuse without password resets."
    if ($SimulateWindowsCli) { Write-Host 'PASS: WSL with Windows Azure CLI uses converted UNC paths for all five JSON request files.' }

    if ($IsWindows -and (Get-Command bash -ErrorAction SilentlyContinue)) {
        $shimDirectory = Join-Path $testRoot 'mock commands'
        $null = New-Item -ItemType Directory -Path $shimDirectory
        [IO.File]::WriteAllText((Join-Path $shimDirectory 'pwsh'), "#!/usr/bin/env bash`nprintf '%s\n' `"`$@`"`n")
        $bashScript = Join-Path $PSScriptRoot '..\bootstrap-team.sh'
        $forwarded = & bash -c 'export PATH="$(cygpath -u "$1"):$PATH"; bash "$(cygpath -u "$2")" "$3" "$4" westus3 --reuse-existing --yes' `
            test $shimDirectory $bashScript $tenant $subscription
        Assert-True ($LASTEXITCODE -eq 0) 'Git Bash forwarding failed.'
        Assert-True ($forwarded[0] -eq '-NoProfile' -and $forwarded[1] -eq '-File') 'Git Bash did not invoke the PowerShell script.'
        Assert-True ($forwarded[2] -like '*\bootstrap-team.ps1') 'Incorrect PowerShell script path.'
        Assert-True ($forwarded[4] -eq $tenant -and $forwarded[6] -eq $subscription -and
            $forwarded[8] -eq 'westus3' -and $forwarded[9] -eq '-ReuseExisting' -and $forwarded[10] -eq '-Yes') 'Git Bash arguments were not preserved.'
        Write-Host 'PASS: Native Git Bash forwards paths and options to the Windows-safe PowerShell implementation.'
    }
} finally {
    Set-Variable -Name HOME -Value $originalHome -Scope Script -Force
    Remove-Item -LiteralPath $testRoot -Recurse -Force
}
