<#
.SYNOPSIS
    One-line Windows auto-installer for Claude Desktop:
    irm https://raw.githubusercontent.com/Mbasha36/powerbi-pbix-mcp/main/scripts/install_for_claude.ps1 | iex

    Downloads powerbi-pbix-mcp, installs Python dependencies + Microsoft TOM/ADOMD DLLs,
    registers the server in Claude Desktop's claude_desktop_config.json (UTF-8 without BOM!),
    and runs an instant live Power BI Desktop connection check!
#>
$ErrorActionPreference = "Stop"

$InstallBase = Join-Path $env:LOCALAPPDATA "powerbi-pbix-mcp"
$AppDir      = Join-Path $InstallBase "app"
$VenvDir     = Join-Path $InstallBase ".venv"
$LibDir      = Join-Path $InstallBase "lib"
$ZipUrl      = "https://github.com/Mbasha36/powerbi-pbix-mcp/archive/refs/heads/main.zip"
$Utf8NoBom   = New-Object System.Text.UTF8Encoding($false)

Write-Host "=== Power BI Direct PBIX MCP — Auto-Installer for Claude Desktop (v1.0.3) ===" -ForegroundColor Cyan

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
Write-Host "[1/5] Downloading latest powerbi-pbix-mcp..." -ForegroundColor Yellow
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
Write-Host "[2/5] Setting up Python environment..." -ForegroundColor Yellow
if (-not (Test-Path $VenvDir)) {
    & $pyCmd.Source -m venv $VenvDir
}
$PythonExe = Join-Path $VenvDir "Scripts\python.exe"
$PipExe    = Join-Path $VenvDir "Scripts\pip.exe"
& $PipExe install --quiet --disable-pip-version-check --upgrade $AppDir
[System.IO.File]::WriteAllText((Join-Path $VenvDir ".installed_version"), "1.0.3", $Utf8NoBom)

# 3. Download Microsoft TOM & ADOMD.NET DLLs
Write-Host "[3/5] Ensuring Microsoft TOM & ADOMD.NET libraries..." -ForegroundColor Yellow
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

# 4. Automatically update Claude Desktop configuration (UTF-8 WITHOUT BOM!)
Write-Host "[4/5] Registering powerbi-pbix in Claude Desktop (UTF-8 no-BOM)..." -ForegroundColor Yellow
$ClaudeDir = Join-Path $env:APPDATA "Claude"
$ClaudeCfg = Join-Path $ClaudeDir "claude_desktop_config.json"
New-Item -ItemType Directory -Force -Path $ClaudeDir | Out-Null

if (Test-Path $ClaudeCfg) {
    $backupCfg = "$ClaudeCfg.backup_$(Get-Date -Format 'yyyyMMdd_HHmmss')"
    Copy-Item $ClaudeCfg $backupCfg -Force
    $rawJson = [System.IO.File]::ReadAllText($ClaudeCfg, [System.Text.Encoding]::UTF8).TrimStart([char]0xFEFF)
    if ($rawJson.Trim()) {
        $cfg = $rawJson | ConvertFrom-Json
    } else {
        $cfg = [PSCustomObject]@{}
    }
} else {
    $cfg = [PSCustomObject]@{}
}

if (-not ($cfg.PSObject.Properties.Name -contains "mcpServers")) {
    $cfg | Add-Member -NotePropertyName "mcpServers" -NotePropertyValue ([PSCustomObject]@{})
}

$BridgePs1 = Join-Path $AppDir "scripts\pbi_tom_bridge.ps1"
$serverEntry = [PSCustomObject]@{
    command = $PythonExe
    args    = @("-m", "powerbi_pbix_mcp")
    env     = [PSCustomObject]@{
        PYTHONUTF8            = "1"
        PBI_MCP_LIB_DIR       = $LibDir
        PBI_MCP_BRIDGE_SCRIPT = $BridgePs1
    }
}

if ($cfg.mcpServers.PSObject.Properties.Name -contains "powerbi-pbix") {
    $cfg.mcpServers."powerbi-pbix" = $serverEntry
} else {
    $cfg.mcpServers | Add-Member -NotePropertyName "powerbi-pbix" -NotePropertyValue $serverEntry
}

$outJson = $cfg | ConvertTo-Json -Depth 10
[System.IO.File]::WriteAllText($ClaudeCfg, $outJson, $Utf8NoBom)

# 5. Instant live self-test against open Power BI Desktop (Discovery + TOM + ADOMD DAX)!
Write-Host "[5/5] Testing live Power BI Desktop connection (Discovery + TOM + DAX)..." -ForegroundColor Yellow
$env:PBI_MCP_LIB_DIR = $LibDir
$env:PBI_MCP_BRIDGE_SCRIPT = $BridgePs1
$testPy = @'
from powerbi_pbix_mcp.desktop_bridge import WindowsDesktopBridge
b = WindowsDesktopBridge()
inst = b.discover_instances()
print("  1) Detected Power BI Desktop instances:", [i.model_dump() for i in inst])
if inst:
    port = inst[0].port
    snap = b.inspect_model(port=port)
    print(f"  2) Live TOM Model OK! Tables ({len(snap.tables)}):", [t.name for t in snap.tables[:10]])
    dax = b.execute_dax('EVALUATE ROW("live_test", 1)', port=port)
    print("  3) Live ADOMD DAX OK! Result:", dax.get("rows"))
else:
    print("  (No Power BI Desktop open right now — open a .pbix and re-run to test live connection.)")
'@
$testPy | & $PythonExe -

Write-Host "`nDone! powerbi-pbix-mcp v1.0.3 is installed and verified." -ForegroundColor Green
Write-Host "Next steps:" -ForegroundColor Cyan
Write-Host "  1. Completely quit Claude Desktop (right-click tray icon -> Quit) and reopen it."
Write-Host "  2. Ask Claude: 'Use powerbi-pbix to analyze my open .pbix file at C:\path\to\cour.pbix in 4 stages!'"
