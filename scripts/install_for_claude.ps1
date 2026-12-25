<#
.SYNOPSIS
    One-line Windows auto-installer for Claude Desktop:
    irm https://raw.githubusercontent.com/Mbasha36/powerbi-pbix-mcp/main/scripts/install_for_claude.ps1 | iex

    Downloads powerbi-pbix-mcp, installs Python dependencies + Microsoft TOM/ADOMD DLLs,
    and automatically registers the server in Claude Desktop's claude_desktop_config.json!
#>
$ErrorActionPreference = "Stop"

$InstallBase = Join-Path $env:LOCALAPPDATA "powerbi-pbix-mcp"
$AppDir      = Join-Path $InstallBase "app"
$VenvDir     = Join-Path $InstallBase ".venv"
$LibDir      = Join-Path $InstallBase "lib"
$ZipUrl      = "https://github.com/Mbasha36/powerbi-pbix-mcp/archive/refs/heads/main.zip"

Write-Host "=== Power BI Direct PBIX MCP — Auto-Installer for Claude Desktop ===" -ForegroundColor Cyan

# Check Python
$pyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pyCmd) {
    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
}
if (-not $pyCmd) {
    Write-Host "Python 3.11+ is required. Install it from Microsoft Store or https://www.python.org/downloads/ and re-run." -ForegroundColor Red
    exit 1
}

New-Item -ItemType Directory -Force -Path $InstallBase | Out-Null

# 1. Download latest repository archive (no Git needed!)
Write-Host "[1/4] Downloading powerbi-pbix-mcp..." -ForegroundColor Yellow
$TempZip = Join-Path $InstallBase "repo.zip"
$TempExtract = Join-Path $InstallBase "extract_tmp"
Invoke-WebRequest -Uri $ZipUrl -OutFile $TempZip -UseBasicParsing
if (Test-Path $TempExtract) { Remove-Item $TempExtract -Recurse -Force }
Expand-Archive -Path $TempZip -DestinationPath $TempExtract -Force
Remove-Item $TempZip -Force

$ExtractedRoot = Get-ChildItem -Path $TempExtract -Directory | Select-Object -First 1
if (Test-Path $AppDir) { Remove-Item $AppDir -Recurse -Force }
Move-Item -Path $ExtractedRoot.FullName -Destination $AppDir
Remove-Item $TempExtract -Recurse -Force

# 2. Setup Python virtual environment & install package
Write-Host "[2/4] Setting up Python environment..." -ForegroundColor Yellow
if (-not (Test-Path $VenvDir)) {
    & $pyCmd.Source -m venv $VenvDir
}
$PythonExe = Join-Path $VenvDir "Scripts\python.exe"
$PipExe    = Join-Path $VenvDir "Scripts\pip.exe"
& $PythonExe -m pip install --upgrade pip --quiet
& $PipExe install --quiet $AppDir

# 3. Download Microsoft TOM & ADOMD.NET DLLs
Write-Host "[3/4] Downloading Microsoft TOM & ADOMD.NET libraries..." -ForegroundColor Yellow
New-Item -ItemType Directory -Force -Path $LibDir | Out-Null
$packages = @(
    @{ Id = "Microsoft.AnalysisServices.retail.amd64"; Version = "19.84.1" },
    @{ Id = "Microsoft.AnalysisServices.AdomdClient.retail.amd64"; Version = "19.84.1" }
)
foreach ($pkg in $packages) {
    $pkgDir = Join-Path $LibDir $pkg.Id
    if (-not (Test-Path $pkgDir)) {
        $nupkgUrl = "https://www.nuget.org/api/v2/package/$($pkg.Id)/$($pkg.Version)"
        $z = Join-Path $LibDir "$($pkg.Id).zip"
        Invoke-WebRequest -Uri $nupkgUrl -OutFile $z -UseBasicParsing
        Expand-Archive -Path $z -DestinationPath $pkgDir -Force
        Remove-Item $z -Force
    }
}

# 4. Automatically update Claude Desktop configuration
Write-Host "[4/4] Registering powerbi-pbix in Claude Desktop..." -ForegroundColor Yellow
$ClaudeDir = Join-Path $env:APPDATA "Claude"
$ClaudeCfg = Join-Path $ClaudeDir "claude_desktop_config.json"
New-Item -ItemType Directory -Force -Path $ClaudeDir | Out-Null

if (Test-Path $ClaudeCfg) {
    $backupCfg = "$ClaudeCfg.backup_$(Get-Date -Format 'yyyyMMdd_HHmmss')"
    Copy-Item $ClaudeCfg $backupCfg -Force
    $cfg = Get-Content -Path $ClaudeCfg -Raw -Encoding UTF8 | ConvertFrom-Json
} else {
    $cfg = [PSCustomObject]@{}
}

if (-not ($cfg.PSObject.Properties.Name -contains "mcpServers")) {
    $cfg | Add-Member -NotePropertyName "mcpServers" -NotePropertyValue ([PSCustomObject]@{})
}

$serverEntry = [PSCustomObject]@{
    command = $PythonExe
    args    = @("-m", "powerbi_pbix_mcp")
    env     = [PSCustomObject]@{
        PBI_MCP_LIB_DIR       = $LibDir
        PBI_MCP_BRIDGE_SCRIPT = (Join-Path $AppDir "scripts\pbi_tom_bridge.ps1")
    }
}

if ($cfg.mcpServers.PSObject.Properties.Name -contains "powerbi-pbix") {
    $cfg.mcpServers."powerbi-pbix" = $serverEntry
} else {
    $cfg.mcpServers | Add-Member -NotePropertyName "powerbi-pbix" -NotePropertyValue $serverEntry
}

$cfg | ConvertTo-Json -Depth 10 | Set-Content -Path $ClaudeCfg -Encoding UTF8

Write-Host "`nDone! powerbi-pbix-mcp is now installed and connected to Claude Desktop." -ForegroundColor Green
Write-Host "Next steps:" -ForegroundColor Cyan
Write-Host "  1. Completely quit Claude Desktop (right-click system tray icon -> Quit) and reopen it."
Write-Host "  2. Open your .pbix file in Power BI Desktop."
Write-Host "  3. Ask Claude: 'Use powerbi-pbix to analyze my open .pbix file in 4 stages!'"
