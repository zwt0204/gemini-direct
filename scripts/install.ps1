[CmdletBinding()]
param(
    [string]$Distribution,
    [string]$LinuxUser,
    [string]$ConfigPath,
    [string]$OutputDirectory,
    [switch]$DryRun,
    [switch]$ForceAgentManifests
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
if (-not $ConfigPath) { $ConfigPath = Join-Path $repo 'config/accounts.json' }
$ConfigPath = [IO.Path]::GetFullPath($ConfigPath)
if (-not $OutputDirectory) { $OutputDirectory = Join-Path $env:USERPROFILE '.gemini/config/plugins/gemini-web-direct' }
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) { throw 'WSL is required. Install WSL and Python 3 in your default distribution first.' }
$wslOptions = @()
if ($Distribution) { $wslOptions += @('-d', $Distribution) }
if ($LinuxUser) { $wslOptions += @('--user', $LinuxUser) }
function Invoke-Wsl([string[]]$Arguments) {
    $result = & wsl.exe @wslOptions --exec @Arguments
    if ($LASTEXITCODE -ne 0) { throw "WSL command failed: $($Arguments[0]) (exit $LASTEXITCODE)" }
    return ($result -join "`n").Trim()
}
function Convert-ToWsl([string]$Path) {
    return Invoke-Wsl -Arguments @('wslpath', '-a', '-u', $Path)
}
function Assert-NoLink([string]$Path) {
    $cursor = $Path
    while ($cursor) {
        if (Test-Path -LiteralPath $cursor) {
            $item = Get-Item -LiteralPath $cursor -Force
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Refusing reparse point: $cursor" }
        }
        $parent = Split-Path -Parent $cursor
        if ($parent -eq $cursor) { break }
        $cursor = $parent
    }
}
Assert-NoLink $OutputDirectory
Assert-NoLink $ConfigPath
$wslRepo = Convert-ToWsl $repo
$wslConfig = Convert-ToWsl $ConfigPath
$null = Invoke-Wsl -Arguments @('python3', '--version')
$null = Invoke-Wsl -Arguments @('test', '-f', "$wslRepo/app/gemini_mcp.py")
$null = Invoke-Wsl -Arguments @('test', '-f', "$wslRepo/scripts/install_agents.py")
if ((Test-Path -LiteralPath $ConfigPath) -and -not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) { throw 'ConfigPath must be a file.' }
$example = Join-Path $repo 'config/accounts.example.json'
$configSource = if (Test-Path -LiteralPath $ConfigPath -PathType Leaf) { $ConfigPath } else { $example }
$config = Get-Content -LiteralPath $configSource -Raw | ConvertFrom-Json
if ($config.accounts -isnot [PSCustomObject] -or @($config.accounts.PSObject.Properties).Count -eq 0) { throw 'Configuration must contain a nonempty accounts object.' }
if (-not $config.accounts.PSObject.Properties['account1']) { throw 'Configuration must contain account1 for the Gemini Direct app.' }
foreach ($account in $config.accounts.PSObject.Properties) {
    $entry = $account.Value
    $uri = $null
    if ($entry -isnot [PSCustomObject] -or $entry.label -isnot [string] -or $entry.base_url -isnot [string] -or
        -not [Uri]::TryCreate($entry.base_url, [UriKind]::Absolute, [ref]$uri) -or
        $uri.Scheme -cne 'http' -or
        $entry.base_url -notmatch '^http://(?:localhost|127\.0\.0\.1|\[::1\])(?=[:/?#]|$)' -or
        $uri.UserInfo -or $entry.base_url -match '^http://[^/]*@' -or $uri.Query -or $uri.Fragment) {
        throw "Invalid account $($account.Name): use a string label and an HTTP loopback base_url without credentials, query or fragment."
    }
}
$agentArgs = @('python3', "$wslRepo/scripts/install_agents.py", '--source-dir', "$wslRepo/app")
if ($ForceAgentManifests) { $agentArgs += '--force' }
$agentPreflight = Invoke-Wsl -Arguments ($agentArgs + @('--dry-run'))
if (-not $DryRun -and $configSource -eq $example) {
    $null = New-Item -ItemType Directory -Path (Split-Path -Parent $ConfigPath) -Force
    Copy-Item -LiteralPath $example -Destination $ConfigPath
}
if (-not $DryRun) { $null = Invoke-Wsl -Arguments @('test', '-r', $wslConfig) }
$serverArgs = @($wslOptions) + @('--exec', 'python3', '-u', "$wslRepo/app/gemini_mcp.py", '--app-only', '--config', $wslConfig)
$mcp = @{ mcpServers = @{ gemini_direct = @{ command = 'wsl.exe'; args = $serverArgs; timeoutSeconds = 180 } } }
$stage = Join-Path ([IO.Path]::GetTempPath()) ('gemini-direct-review-' + [Guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $stage
$utf8 = New-Object Text.UTF8Encoding($false)
[IO.File]::WriteAllText((Join-Path $stage 'mcp_config.json'), ($mcp | ConvertTo-Json -Depth 8), $utf8)
Copy-Item -LiteralPath (Join-Path $repo 'plugin/plugin.json') -Destination $stage
$owned = @('plugin.json', 'mcp_config.json')
if (Test-Path -LiteralPath (Join-Path $repo 'plugin/icon.svg')) {
    Copy-Item -LiteralPath (Join-Path $repo 'plugin/icon.svg') -Destination $stage
    $owned += 'icon.svg'
}
if ($DryRun) {
    Write-Output "Dry run: generated plugin files at $stage"
    Write-Output "Proposed plugin target: $OutputDirectory"
    Write-Output "Configuration: $ConfigPath (source: $configSource)"
    Get-Content -LiteralPath (Join-Path $stage 'mcp_config.json')
    Write-Output $agentPreflight
    return
}
$null = New-Item -ItemType Directory -Path $OutputDirectory -Force
$backup = Join-Path $OutputDirectory ('backups/' + [Guid]::NewGuid().ToString('N'))
Assert-NoLink $backup
$installed = @()
try {
    foreach ($file in $owned) {
        $target = Join-Path $OutputDirectory $file
        Assert-NoLink $target
        if (Test-Path -LiteralPath $target) {
            $null = New-Item -ItemType Directory -Path $backup -Force
            Copy-Item -LiteralPath $target -Destination (Join-Path $backup $file)
        }
        $temporary = Join-Path $OutputDirectory ('.install-' + [Guid]::NewGuid().ToString('N'))
        Copy-Item -LiteralPath (Join-Path $stage $file) -Destination $temporary
        try { Move-Item -LiteralPath $temporary -Destination $target -Force } finally {
            if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary }
        }
        $installed += $file
    }
    Invoke-Wsl -Arguments $agentArgs
} catch {
    foreach ($file in $installed) {
        $target = Join-Path $OutputDirectory $file
        $old = Join-Path $backup $file
        if (Test-Path -LiteralPath $old) { Copy-Item -LiteralPath $old -Destination $target -Force }
        else { Remove-Item -LiteralPath $target -Force }
    }
    throw
} finally { Remove-Item -LiteralPath $stage -Recurse -Force }
Write-Output "Installed Gemini Direct at $OutputDirectory"
Write-Output 'Restart Gemini to load the plugin. An AGY CLI is required for project execution; pure chat does not require it.'
