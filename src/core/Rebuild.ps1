# Run from a trusted Windows PowerShell console. Without switches this only previews.
[CmdletBinding()]
param([switch]$Tools, [switch]$Python, [switch]$Extensions, [switch]$Npm)
$ErrorActionPreference = 'Stop'
$recipe = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'recipe.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ($recipe.format -ne 'pix-workstation-1') { throw 'Wrong recipe' }
$toolsList = @('Git.Git','Microsoft.VisualStudioCode','OpenJS.NodeJS.LTS','astral-sh.uv')
$versions = @($recipe.environments | ForEach-Object {
    if ($_.python -match '^(3\.[0-9]{1,2})(\.[0-9]+)?$') { $Matches[1] }
} | Sort-Object -Unique)
if (!$versions.Count) { $versions = @('3.11') }
foreach ($v in $versions) { $toolsList += "Python.Python.$v" }
Write-Host "Suggested tools: $toolsList"
Write-Host 'Review recipe.json before installing anything. Options: -Tools -Python -Extensions -Npm'
Write-Host 'Use trusted sources only. Package installs may execute third-party code.'
$recipe.environments | Select-Object path,python,@{Name='Packages';Expression={$_.packages.Count}} | Format-Table
function Confirm-Item([string]$label) { return (Read-Host "$label [y/N]") -eq 'y' }
function Check-Result { if ($LASTEXITCODE -ne 0) { throw "Install failed: $LASTEXITCODE" } }
# Never run an executable from restored project folders or evaluate recipe text.
Push-Location -LiteralPath $HOME
try {
    if ($Tools) {
        foreach ($id in $toolsList) {
            if (Confirm-Item "Install $id via winget") {
                & winget.exe install --exact --id $id --source winget --no-upgrade
                Check-Result
            }
        }
        Write-Host 'Open a fresh shell after installing tools to refresh PATH.'
    }
    if ($Python) {
        foreach ($envInfo in $recipe.environments) {
            if ($envInfo.python -notmatch '^(3\.[0-9]{1,2})(\.[0-9]+)?$') {
                Write-Warning "Missing Python version: $($envInfo.path)"; continue
            }
            $version = '-' + $Matches[1]
            $packages = @($envInfo.packages | Where-Object {
                $_ -is [string] -and $_ -match '^[A-Za-z0-9_][A-Za-z0-9_.]*==[A-Za-z0-9_.+!]+$'
            })
            if ($packages.Count -ne $envInfo.packages.Count) { throw 'Invalid package name' }
            if (!(Confirm-Item "Create new Python $version environment for $($envInfo.path): $packages")) { continue }
            $dest = Join-Path $PSScriptRoot ('env-' + [guid]::NewGuid().ToString('N').Substring(0,10))
            New-Item -ItemType Directory -Path $dest | Out-Null
            & py.exe $version -I -m venv $dest
            Check-Result
            $exe = Join-Path $dest 'Scripts\python.exe'
            Write-Host "Select in IDE: $exe for $($envInfo.path)"
            if ($packages.Count) {
                $pins = Join-Path $dest 'pins.txt'
                Set-Content -LiteralPath $pins -Value $packages -Encoding ASCII
                & $exe -I -m pip install --only-binary=:all: -r $pins
                Check-Result
            }
        }
    }
    if ($Extensions) {
        foreach ($ext in $recipe.extensions) {
            if ($ext -is [string] -and $ext -match '^([a-z0-9-]+\.[a-z0-9-]+)-(\d+\.\d+\.\d+)(-win32-\w+)?$') {
                $id = $Matches[1] + '@' + $Matches[2]
                if (Confirm-Item "Install VS Code extension $id") { & code.cmd --install-extension $id; Check-Result }
            }
        }
    }
    if ($Npm) {
        foreach ($pkg in $recipe.npm) {
            if ($pkg -is [string] -and $pkg -match '^(@[a-z0-9_.-]+/)?[a-z0-9][a-z0-9_.-]*@\d+\.\d+\.\d+([-+][a-z0-9.-]+)?$') {
                if (Confirm-Item "Install global npm package $pkg") { & npm.cmd install -g $pkg; Check-Result }
            }
        }
    }
} finally { Pop-Location }
