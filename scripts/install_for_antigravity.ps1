<#
.SYNOPSIS
    One-line Windows auto-installer for Antigravity (Desktop App / IDE / CLI):
    irm https://raw.githubusercontent.com/Mbasha36/powerbi-pbix-mcp/main/scripts/install_for_antigravity.ps1 | iex

    1. Downloads latest powerbi-pbix-mcp & sets up Python venv + Microsoft TOM/ADOMD DLLs
    2. Registers `powerbi-pbix` in %USERPROFILE%\.gemini\config\mcp_config.json (UTF-8 no-BOM)
    3. Installs the 4-stage Agent Skill into %USERPROFILE%\.gemini\config\skills\powerbi-4stage-pbix-builder\SKILL.md
    4. Runs a live connection self-test against your open Power BI Desktop (.pbix)
#>
$ErrorActionPreference = "Stop"

$InstallBase = Join-Path $env:LOCALAPPDATA "powerbi-pbix-mcp"
$AppDir      = Join-Path $InstallBase "app"
$VenvDir     = Join-Path $InstallBase ".venv"
$LibDir      = Join-Path $InstallBase "lib"
$ZipUrl      = "https://github.com/Mbasha36/powerbi-pbix-mcp/archive/refs/heads/main.zip"
$Utf8NoBom   = New-Object System.Text.UTF8Encoding($false)

Write-Host "=== Power BI Direct PBIX MCP — Auto-Installer for Antigravity (v1.0.3) ===" -ForegroundColor Cyan

# Check Python
$pyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pyCmd) { $pyCmd = Get-Command py -ErrorAction SilentlyContinue }
if (-not $pyCmd) {
    Write-Host "Python 3.11+ is required. Install it from Microsoft Store or https://www.python.org/downloads/ and re-run." -ForegroundColor Red
    exit 1
}

New-Item -ItemType Directory -Force -Path $InstallBase | Out-Null

# 1. Download latest repository archive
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

# 3. Ensure Microsoft TOM & ADOMD.NET DLLs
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

# 4. Register MCP server + 4-stage Skill in Antigravity global config (~/.gemini/config/)
Write-Host "[4/5] Registering powerbi-pbix MCP + Skill in Antigravity..." -ForegroundColor Yellow
$BridgePs1 = Join-Path $AppDir "scripts\pbi_tom_bridge.ps1"

$AgyConfigPaths = @(
    (Join-Path $env:USERPROFILE ".gemini\config\mcp_config.json"),
    (Join-Path $env:USERPROFILE ".gemini\antigravity\mcp_config.json")
)

$serverEntry = [PSCustomObject]@{
    command = $PythonExe
    args    = @("-m", "powerbi_pbix_mcp")
    env     = [PSCustomObject]@{
        PYTHONUTF8            = "1"
        PBI_MCP_LIB_DIR       = $LibDir
        PBI_MCP_BRIDGE_SCRIPT = $BridgePs1
    }
}

foreach ($cfgPath in $AgyConfigPaths) {
    $cfgDir = Split-Path -Parent $cfgPath
    # Always write ~/.gemini/config/mcp_config.json; update ~/.gemini/antigravity/mcp_config.json if that folder exists
    if (($cfgPath -like "*\.gemini\config\*") -or (Test-Path $cfgDir)) {
        New-Item -ItemType Directory -Force -Path $cfgDir | Out-Null
        if (Test-Path $cfgPath) {
            Copy-Item $cfgPath "$cfgPath.backup_$(Get-Date -Format 'yyyyMMdd_HHmmss')" -Force
            $rawJson = [System.IO.File]::ReadAllText($cfgPath, [System.Text.Encoding]::UTF8).TrimStart([char]0xFEFF)
            $cfg = if ($rawJson.Trim()) { $rawJson | ConvertFrom-Json } else { [PSCustomObject]@{} }
        } else {
            $cfg = [PSCustomObject]@{}
        }
        if (-not ($cfg.PSObject.Properties.Name -contains "mcpServers")) {
            $cfg | Add-Member -NotePropertyName "mcpServers" -NotePropertyValue ([PSCustomObject]@{})
        }
        if ($cfg.mcpServers.PSObject.Properties.Name -contains "powerbi-pbix") {
            $cfg.mcpServers."powerbi-pbix" = $serverEntry
        } else {
            $cfg.mcpServers | Add-Member -NotePropertyName "powerbi-pbix" -NotePropertyValue $serverEntry
        }
        [System.IO.File]::WriteAllText($cfgPath, ($cfg | ConvertTo-Json -Depth 10), $Utf8NoBom)
        Write-Host "  Updated: $cfgPath" -ForegroundColor Gray
    }
}

# Install the 4-stage Skill so Antigravity enforces the 4 stages automatically
$SkillDestDir = Join-Path $env:USERPROFILE ".gemini\config\skills\powerbi-4stage-pbix-builder"
New-Item -ItemType Directory -Force -Path $SkillDestDir | Out-Null
Copy-Item (Join-Path $AppDir "SKILL.md") (Join-Path $SkillDestDir "SKILL.md") -Force
Write-Host "  Installed 4-Stage Skill: $SkillDestDir\SKILL.md" -ForegroundColor Gray

# 5. Live self-test against open Power BI Desktop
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

Write-Host "`nDone! powerbi-pbix-mcp is now connected to Antigravity!" -ForegroundColor Green
Write-Host "Next steps:" -ForegroundColor Cyan
Write-Host "  1. Open Antigravity Desktop / IDE in a LOCAL Windows session (not a Remote/Cloud Linux session)."
Write-Host "  2. Check Plugins -> Installed -> MCP Servers (or IDE: ... -> MCP Servers) and click Refresh if needed."
Write-Host "  3. Make sure your .pbix is open in Power BI Desktop, then start a new local chat and ask to analyze it in 4 stages!"
