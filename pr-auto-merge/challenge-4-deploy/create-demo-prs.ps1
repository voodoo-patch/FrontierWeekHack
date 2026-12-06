#Requires -Version 5.1
[CmdletBinding(SupportsShouldProcess)]
param(
    [ValidateSet('all', 'minor-compat-risk', 'docs-only')]
    [string] $Case = 'all'
)

$ErrorActionPreference = 'Stop'
$repo = 'voodoo-patch/FrontierWeekHack'
$remote = "https://github.com/$repo.git"
$base = 'demo/pr-intake-base'
$createAll = $Case -eq 'all'
$cases = [ordered]@{
    'minor-pass' = 'Minor logger upgrade (contract passes)'
    'minor-contract-fail' = 'Minor serializer upgrade (contract fails)'
    'minor-compat-risk' = 'Minor serializer upgrade (optional-field compatibility risk)'
}
if (-not $createAll) {
    $title = if ($Case -eq 'docs-only') { 'Markdown-only workshop guidance' } else { $cases[$Case] }
    $cases = [ordered]@{ $Case = $title }
}
$dependencyFiles = @(
    'pr-auto-merge/demo/npm/package-lock.json',
    'pr-auto-merge/demo/npm/package.json'
)

function Invoke-GitCommand {
    param([string[]] $Arguments)
    & git @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Git failed: $($Arguments -join ' ')." }
}

Get-Command git, gh, python | Out-Null
$root = Invoke-GitCommand @('-C', $PSScriptRoot, 'rev-parse', '--show-toplevel')
$heads = @($cases.Keys | ForEach-Object { "demo/pr-intake-$_" })
$refs = @("refs/heads/$base") + @($heads | ForEach-Object { "refs/heads/$_" })
$remoteHeads = @(Invoke-GitCommand (@('-C', $root, 'ls-remote', '--heads', $remote) + $refs))
$baseEntry = @($remoteHeads | Where-Object { $_.EndsWith("`trefs/heads/$base") })
if ($baseEntry.Count -ne 1) {
    throw "Publish the trusted $base branch on $repo before creating demo PRs."
}
if ($remoteHeads.Count -ne 1) {
    throw 'One or more demo head branches already exist. Inspect or finish those PRs rather than overwriting them.'
}
$baseSha = ($baseEntry[0] -split "`t")[0]
$triggers = [ordered]@{
    'pr-intake-demo.yml' = 'pull_request_target'
    'pr-intake-approval.yml' = 'workflow_run'
}
$defaultBranch = & gh api --hostname github.com "repos/$repo" --jq '.default_branch'
if ($LASTEXITCODE -ne 0 -or $defaultBranch -cne 'main') {
    throw 'Could not verify main as the default branch.'
}
foreach ($entry in $triggers.GetEnumerator()) {
    $path = ".github/workflows/$($entry.Key)"
    $content = & gh api --hostname github.com "repos/$repo/contents/${path}?ref=main" --jq '.content'
    if ($LASTEXITCODE -ne 0 -or -not $content) { throw "Publish $path on main first." }
    $workflow = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String(($content -join '')))
    if ($workflow -cnotmatch "(?m)^  $($entry.Value):[ \t]*\r?$") {
        throw "Publish $path with its $($entry.Value) trigger on main first."
    }
    if ($entry.Value -eq 'pull_request_target') {
        foreach ($head in $heads) {
            if (-not $workflow.Contains('"' + $head + '"')) {
                throw "Publish $path with '$head' in the demo head allowlist on main first."
            }
        }
    }
}
$canPush = & gh api --hostname github.com "repos/$repo" --jq '.permissions.push'
if ($LASTEXITCODE -ne 0 -or $canPush -ne 'true') {
    throw "Sign in to gh with an account that can push to $repo and create same-repository PRs."
}

$operation = if ($createAll) { 'Publish three demo branches, open PRs, and trigger synchronize' }
    else { "Publish the $Case branch and open its PR" }
if (-not $PSCmdlet.ShouldProcess("$repo -> $base", $operation)) {
    return
}

$worktree = Join-Path ([IO.Path]::GetTempPath()) ("pr-intake-" + [guid]::NewGuid().ToString('N'))
Invoke-GitCommand @('-C', $root, 'fetch', '--no-tags', '--no-write-fetch-head', $remote, $baseSha) | Out-Host
Invoke-GitCommand @('-C', $root, 'worktree', 'add', '--detach', $worktree, $baseSha) | Out-Host
try {
    $initial = @()
    $createLeases = @()
    $followUps = @()
    $updateLeases = @()
    foreach ($scenario in $cases.Keys) {
        $head = "demo/pr-intake-$scenario"
        $ref = "refs/heads/$head"
        $files = if ($scenario -eq 'docs-only') { @('pr-auto-merge/README.md') } else { $dependencyFiles }
        Invoke-GitCommand @('-C', $worktree, 'switch', '--detach', $baseSha) | Out-Host
        Push-Location (Join-Path $root 'pr-auto-merge')
        try {
            & python -B -m prototype.demo_case $scenario --files-root $worktree
            if ($LASTEXITCODE -ne 0) { throw "Could not generate $scenario. Activate the lab's Python environment first." }
        }
        finally { Pop-Location }
        Invoke-GitCommand (@('-C', $worktree, 'add', '--') + $files)
        Invoke-GitCommand @('-C', $worktree, 'commit', '-m', "Demo: $($cases[$scenario])") | Out-Host
        $sha = Invoke-GitCommand @('-C', $worktree, 'rev-parse', 'HEAD')
        $changed = @(Invoke-GitCommand @('-C', $worktree, 'diff', '--name-only', $baseSha, $sha))
        if ($changed.Count -ne $files.Count -or ($changed | Where-Object { $_ -cnotin $files })) {
            throw "Unexpected files changed for $scenario; no demo branch was pushed."
        }
        $initial += "${sha}:$ref"
        $createLeases += "--force-with-lease=${ref}:"

        if ($createAll) {
            Invoke-GitCommand @('-C', $worktree, 'commit', '--allow-empty', '-m', "Demo: trigger synchronize for $scenario") | Out-Host
            $nextSha = Invoke-GitCommand @('-C', $worktree, 'rev-parse', 'HEAD')
            $parent = Invoke-GitCommand @('-C', $worktree, 'rev-parse', "$nextSha^")
            if ($parent -cne $sha) {             throw "The follow-up commit for $scenario must extend its initial commit." }
            Invoke-GitCommand @('-C', $worktree, 'diff', '--quiet', $sha, $nextSha)
            $followUps += "${nextSha}:$ref"
            $updateLeases += "--force-with-lease=${ref}:$sha"
        }
    }

    $currentRefs = @(Invoke-GitCommand (@('-C', $root, 'ls-remote', '--heads', $remote) + $refs))
    if ($currentRefs.Count -ne 1 -or $currentRefs[0] -cne $baseEntry[0]) {
        throw 'The published demo refs changed during preparation. Inspect them before retrying.'
    }
    # The first push can only create refs; the second can only advance our initial commits.
    $push = @('-C', $worktree, 'push', '--atomic', '--no-follow-tags')
    Invoke-GitCommand ($push + $createLeases + @($remote) + $initial) | Out-Host
    foreach ($scenario in $cases.Keys) {
        $head = "demo/pr-intake-$scenario"
        $body = if ($scenario -eq 'docs-only') {
            'A Markdown-only workshop note for the Foundry approval demo. Do not merge.'
        } else { 'Synthetic dependency update for the Foundry recommendation-only demo. Do not merge.' }
        $url = & gh pr create --repo "github.com/$repo" --base $base --head $head `
            --title "PR intake demo: $($cases[$scenario])" `
            --body $body
        if ($LASTEXITCODE -ne 0) { throw "Could not open the PR for $head. The demo branches may already be published." }
        Write-Host "${scenario}: $url"
    }
    if ($followUps.Count -gt 0) {
        Invoke-GitCommand ($push + $updateLeases + @($remote) + $followUps) | Out-Host
        Write-Host 'Pushed the follow-up commits. Request reviews on those final heads.'
    }
}
finally {
    & git -C $root worktree remove --force $worktree
    if ($LASTEXITCODE -ne 0) { Write-Warning "Could not clean up the temporary worktree at '$worktree'." }
}
