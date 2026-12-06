#Requires -Version 5.1
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)]
    [ValidatePattern('^/subscriptions/[0-9a-f-]{36}/resourceGroups/[^/?#]+/providers/Microsoft\.CognitiveServices/accounts/[a-z0-9_.-]+/projects/[a-z0-9_.-]+$')]
    [string] $ProjectResourceId,

    [ValidatePattern('^[0-9a-f]{40}$')]
    [string] $WorkflowSha,

    [ValidatePattern('^[a-zA-Z0-9_.:/@%+-]+$')]
    [string] $GitHubSubject,

    [switch] $SetGitHubVariables
)

$ErrorActionPreference = 'Stop'
$repo = 'voodoo-patch/FrontierWeekHack'
$workflowPath = '.github/workflows/pr-intake-reusable.yml'
$workflowName = "$repo/$workflowPath"
$agentName = 'pr-auto-merge-workflow-v2'
$scope = "$ProjectResourceId/agents/$agentName"
$role = 'Foundry Agent Consumer'
$graph = 'https://graph.microsoft.com'
$issuer = 'https://token.actions.githubusercontent.com'
$audience = 'api://AzureADTokenExchange'

function Invoke-AzJson {
    param([string[]] $Arguments)
    $result = & az @Arguments --only-show-errors --output json
    if ($LASTEXITCODE -ne 0) { throw "Azure CLI failed: $($Arguments[0..1] -join ' ')." }
    if ($result) {
        $parsed = $result -join "`n" | ConvertFrom-Json
        foreach ($item in $parsed) { $item }
    }
}

function Invoke-GhJson {
    param([string[]] $Arguments)
    $result = & gh @Arguments
    if ($LASTEXITCODE -ne 0) { throw "GitHub CLI failed: $($Arguments[0..1] -join ' ')." }
    if ($result) {
        $parsed = $result -join "`n" | ConvertFrom-Json
        foreach ($item in $parsed) { $item }
    }
}

function New-GraphObject {
    param([string] $Url, [hashtable] $Body)
    $file = [IO.Path]::GetTempFileName()
    try {
        [IO.File]::WriteAllText($file, ($Body | ConvertTo-Json -Depth 8 -Compress))
        Invoke-AzJson @('rest', '--method', 'post', '--url', $Url, '--body', "@$file")
    }
    finally {
        Remove-Item -LiteralPath $file -Force
    }
}

Get-Command az, gh | Out-Null
$account = Invoke-AzJson @('account', 'show')
$subscriptionId = ($ProjectResourceId -split '/')[2]
if ($account.id -ne $subscriptionId -or $account.environmentName -ne 'AzureCloud' -or -not $account.tenantId) {
    throw "Sign in to Azure public cloud and run 'az account set --subscription $subscriptionId' before setup."
}
$project = Invoke-AzJson @('resource', 'show', '--ids', $ProjectResourceId, '--api-version', '2025-06-01')
$endpoint = ([string] $project.properties.endpoints.'AI Foundry API').TrimEnd('/')
if ($project.id -ne $ProjectResourceId -or
    $endpoint -notmatch '^https://[a-z0-9-]+\.services\.ai\.azure\.com/api/projects/[a-zA-Z0-9_.-]+$') {
    throw 'The supplied resource ID must identify an existing Foundry project with a valid project endpoint.'
}
$null = Invoke-AzJson @('rest', '--method', 'get', '--resource', 'https://ai.azure.com',
    '--url', "$endpoint/agents/${agentName}?api-version=v1")

$repository = Invoke-GhJson @('api', '--hostname', 'github.com', "repos/$repo")
if ($repository.full_name -ne $repo -or $repository.id -notmatch '^[0-9]+$' -or
    $repository.owner.id -notmatch '^[0-9]+$') {
    throw 'Could not verify the immutable GitHub repository and owner IDs.'
}
$ownerName, $repoName = $repository.full_name.Split('/')
$immutableRepo = "repo:$ownerName@$($repository.owner.id)/$repoName@$($repository.id)"
if (-not $PSBoundParameters.ContainsKey('GitHubSubject')) {
    $GitHubSubject = "${immutableRepo}:pull_request"
}
if (-not $WorkflowSha -and -not $GitHubSubject.StartsWith("${immutableRepo}:", [StringComparison]::Ordinal)) {
    throw 'Standard demo trust requires an immutable GitHub subject for this repository.'
}
$caller = Invoke-GhJson @('api', '--hostname', 'github.com',
    "repos/$repo/contents/.github/workflows/pr-intake-demo.yml?ref=demo%2Fpr-intake-base")
$callerText = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($caller.content))
$pins = [regex]::Matches($callerText, "(?m)^[ \t]+uses:[ \t]+$([regex]::Escape($workflowName))@([a-f0-9]{40})[ \t]*(?:#[^\r\n]*)?\r?$")
if ($pins.Count -ne 1) {
    throw "Pin $workflowName to one full commit SHA in the published demo caller before setup."
}
$publishedSha = $pins[0].Groups[1].Value
if ($WorkflowSha -and $publishedSha -cne $WorkflowSha.ToLowerInvariant()) {
    throw "The published demo caller pins $publishedSha, not the requested -WorkflowSha $WorkflowSha."
}
$workflowRef = "$workflowName@$publishedSha"
$reusable = Invoke-GhJson @('api', '--hostname', 'github.com',
    "repos/$repo/contents/${workflowPath}?ref=$publishedSha")
if ($reusable.type -ne 'file' -or $reusable.path -cne $workflowPath) {
    throw 'The reusable workflow file must already exist on GitHub at the published SHA.'
}

# Hash the full identity to fit the Entra tag limit without changing existing app names.
$legacyMarker = "frontierweek-pr-intake:$($repository.id):$($scope.ToLowerInvariant())"
$hash = [Security.Cryptography.SHA256]::Create()
try { $digest = [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($legacyMarker))).Replace('-', '').ToLowerInvariant() }
finally { $hash.Dispose() }
$marker = "frontierweek-pr-intake:$digest"
Write-Host "Entra app tag: $marker"
$appName = "frontierweek-pr-intake-$($digest.Substring(0, 16))"
$apps = @(Invoke-AzJson @('ad', 'app', 'list', '--display-name', $appName) |
    Where-Object { $_.displayName -ceq $appName })
if ($apps.Count -gt 1 -or
    ($apps.Count -eq 1 -and $marker -cnotin $apps[0].tags -and $legacyMarker -cnotin $apps[0].tags)) {
    throw "The app name '$appName' is not unique to this setup. Inspect it in Entra before proceeding."
}

$variables = [ordered]@{
    PR_DEMO_AZURE_TENANT_ID = $account.tenantId
    PR_DEMO_FOUNDRY_PROJECT_ENDPOINT = $endpoint
    PR_DEMO_AZURE_CLIENT_ID = if ($apps.Count) { $apps[0].appId } else { $null }
}
$existingVariables = @{}
if ($SetGitHubVariables) {
    if (-not $repository.permissions.push) { throw 'GitHub access does not allow setting repository Actions variables.' }
    $pages = Invoke-GhJson @('api', '--hostname', 'github.com', '--paginate', '--slurp',
        "repos/$repo/actions/variables?per_page=100")
    foreach ($page in $pages) {
        foreach ($entry in $page.variables) { $existingVariables[$entry.name] = $entry.value }
    }
    foreach ($key in $variables.Keys) {
        if ($existingVariables.ContainsKey($key) -and $existingVariables[$key] -cne $variables[$key]) {
            throw "Refusing to replace existing GitHub Actions variable $key. Verify its intended value before proceeding."
        }
    }
}

$credential = @{
    name = 'trusted-pr-intake'
    issuer = $issuer
    audiences = @($audience)
}
$credentialVersion = 'v1.0'
$trust = "standard GitHub OIDC for $GitHubSubject"
if ($WorkflowSha) {
    $credential.claimsMatchingExpression = @{
        value = "claims['sub'] eq '$GitHubSubject' and claims['repository_id'] eq '$($repository.id)' and claims['repository_owner_id'] eq '$($repository.owner.id)' and claims['job_workflow_ref'] eq '$workflowRef'"
        languageVersion = 1
    }
    $credentialVersion = 'beta'
    $trust = "SHA-bound GitHub OIDC for $workflowRef"
}
else {
    $credential.subject = $GitHubSubject
}
$target = "Entra app '$appName' and Foundry agent '$agentName' in project '$($project.name)'"
if ($SetGitHubVariables) { $target += ", plus Actions variables on $repo" }
if (-not $PSCmdlet.ShouldProcess($target, "Provision $trust")) { return }

$app = if ($apps.Count) { $apps[0] } else {
    New-GraphObject "$graph/v1.0/applications" @{
        displayName = $appName
        signInAudience = 'AzureADMyOrg'
        tags = @($marker)
    }
}
$appUrl = "$graph/v1.0/applications/$($app.id)"
$app = Invoke-AzJson @('rest', '--method', 'get', '--url',
    "$appUrl`?`$select=id,appId,signInAudience,passwordCredentials,keyCredentials")
if ($app.appId -notmatch '^[0-9a-f-]{36}$' -or $app.signInAudience -ne 'AzureADMyOrg' -or
    $app.passwordCredentials -or $app.keyCredentials) {
    throw 'Could not verify a dedicated single-tenant Entra app with no passwords or certificates.'
}

$credentialPath = "applications/$($app.id)/federatedIdentityCredentials"
# Inspect beta so a legacy claims-matching credential is visible during migration.
$federation = Invoke-AzJson @('rest', '--method', 'get', '--url', "$graph/beta/$credentialPath")
$existing = @($federation.value | Where-Object { $_ })
if ($federation.'@odata.nextLink' -or $existing.Count -gt 1) {
    throw 'The dedicated Entra app has unexpected federated credentials. Inspect it before proceeding.'
}
if ($existing.Count -eq 1) {
    $current = $existing[0]
    $matchesTrust = if ($WorkflowSha) {
        -not $current.subject -and
            $current.claimsMatchingExpression.value -ceq $credential.claimsMatchingExpression.value -and
            $current.claimsMatchingExpression.languageVersion -eq 1
    }
    else {
        $current.subject -ceq $GitHubSubject -and -not $current.claimsMatchingExpression
    }
    if ($current.name -cne $credential.name -or $current.issuer -cne $issuer -or
        $current.audiences.Count -ne 1 -or $current.audiences[0] -cne $audience -or
        -not $matchesTrust) {
        throw "The existing federated credential differs from requested $trust. Review and explicitly remove the old credential before rerunning setup; keep the app and its role assignment."
    }
}
else {
    $null = New-GraphObject "$graph/$credentialVersion/$credentialPath" $credential
}

$principal = @(Invoke-AzJson @('ad', 'sp', 'list', '--filter', "appId eq '$($app.appId)'"))
if ($principal.Count -gt 1) { throw 'More than one service principal matched the dedicated app.' }
if (-not $principal.Count) {
    $principal = @(Invoke-AzJson @('ad', 'sp', 'create', '--id', $app.appId))
}
$principalId = $principal[0].id
if ($principal.Count -ne 1 -or $principalId -notmatch '^[0-9a-f-]{36}$') {
    throw 'Could not verify the Entra service principal object ID.'
}
$assignments = @(Invoke-AzJson @('role', 'assignment', 'list', '--assignee-object-id', $principalId,
    '--scope', $scope, '--fill-principal-name', 'false'))
if (-not ($assignments | Where-Object { $_.scope -eq $scope -and $_.roleDefinitionName -eq $role })) {
    $null = Invoke-AzJson @('role', 'assignment', 'create', '--assignee-object-id', $principalId,
        '--assignee-principal-type', 'ServicePrincipal', '--role', $role, '--scope', $scope)
}

$variables['PR_DEMO_AZURE_CLIENT_ID'] = $app.appId
if ($SetGitHubVariables) {
    foreach ($key in $variables.Keys) {
        if ($existingVariables.ContainsKey($key)) { continue }
        & gh api --hostname github.com --method POST "repos/$repo/actions/variables" -f "name=$key" -f "value=$($variables[$key])" |
            Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Could not set $key. Fix GitHub access and rerun; the Azure setup can be reused." }
    }
    Write-Host "OIDC provisioned and Actions variables configured on $repo."
}
else {
    Write-Host "OIDC provisioned. Configure these repository Actions variables on ${repo}:"
    foreach ($key in $variables.Keys) { Write-Host "$key=$($variables[$key])" }
}
