<#
.SYNOPSIS
    One-click Windows setup for powerbi-pbix-mcp:
    1. Creates Python virtual environment & installs powerbi-pbix-mcp
    2. Downloads Microsoft TOM & ADOMD.NET NuGet DLLs into ./lib if not already present
    3. Prints ready-to-paste MCP config for Claude Desktop, Antigravity, Cursor, and VS Code
#>
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$VenvDir  = Join-Path $RepoRoot ".venv"
$LibDir   = Join-Path $RepoRoot "lib"

Write-Host "=== Power BI Direct PBIX MCP Setup ===" -ForegroundColor Cyan

# 1. Python venv
if (-not (Test-Path $VenvDir)) {
    Write-Host "[1/3] Creating Python virtual environment..." -ForegroundColor Yellow
    python -m venv $VenvDir
}
$PythonExe = Join-Path $VenvDir "Scripts\python.exe"
$PipExe    = Join-Path $VenvDir "Scripts\pip.exe"

Write-Host "[2/3] Installing powerbi-pbix-mcp and dependencies..." -ForegroundColor Yellow
& $PythonExe -m pip install --upgrade pip
& $PipExe install -e "$RepoRoot[offline]"

# 2. Download TOM & ADOMD.NET DLLs directly from NuGet.org API (zero extra CLI needed!)
Write-Host "[3/3] Ensuring Microsoft TOM & ADOMD.NET libraries in ./lib ..." -ForegroundColor Yellow
New-Item -ItemType Directory -Force -Path $LibDir | Out-Null

$packages = @(
    @{ Id = "Microsoft.AnalysisServices.retail.amd64"; Version = "19.84.1" },
    @{ Id = "Microsoft.AnalysisServices.AdomdClient.retail.amd64"; Version = "19.84.1" }
)

foreach ($pkg in $packages) {
    $pkgDir = Join-Path $LibDir $pkg.Id
    if (-not (Test-Path $pkgDir)) {
        $nupkgUrl = "https://www.nuget.org/api/v2/package/$($pkg.Id)/$($pkg.Version)"
        $zipPath  = Join-Path $LibDir "$($pkg.Id).zip"
        Write-Host "  Downloading $($pkg.Id) $($pkg.Version)..."
        Invoke-WebRequest -Uri $nupkgUrl -OutFile $zipPath -UseBasicParsing
        Expand-Archive -Path $zipPath -DestinationPath $pkgDir -Force
        Remove-Item $zipPath -Force
    } else {
        Write-Host "  Already present: $($pkg.Id)" -ForegroundColor Green
    }
}

Write-Host "`nSetup complete!" -ForegroundColor Green
Write-Host "Add this to your MCP client configuration (Claude Desktop / Antigravity / Cursor / VS Code):`n" -ForegroundColor Cyan

$configJson = @{
    mcpServers = @{
        "powerbi-pbix" = @{
            command = $PythonExe
            args    = @("-m", "powerbi_pbix_mcp")
        }
    }
} | ConvertTo-Json -Depth 5

Write-Host $configJson
