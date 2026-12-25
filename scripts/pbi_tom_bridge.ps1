<#
.SYNOPSIS
    Power BI Desktop Live TOM & ADOMD.NET Bridge for powerbi-pbix-mcp.
    Connects directly to an open .pbix inside Power BI Desktop (Store or Non-Store)
    over its local Analysis Services instance (msmdsrv.exe).
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$PayloadPath
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Write-JsonResult {
    param([hashtable]$Data)
    $Data | ConvertTo-Json -Depth 15 -Compress
}

$Script:BridgeScriptDir = $PSScriptRoot

function Find-AnalysisServicesDlls {
    $scriptDir = $Script:BridgeScriptDir
    $repoRoot = if ($scriptDir) { Split-Path -Parent $scriptDir } else { "" }

    $searchRoots = @()
    if ($env:PBI_MCP_LIB_DIR) { $searchRoots += $env:PBI_MCP_LIB_DIR }
    if ($env:LOCALAPPDATA) { $searchRoots += (Join-Path $env:LOCALAPPDATA "powerbi-pbix-mcp\lib") }
    if ($repoRoot) { $searchRoots += (Join-Path $repoRoot "lib") }
    $searchRoots += @(
        "$env:ProgramFiles\Microsoft Power BI Desktop\bin",
        "$env:ProgramFiles\DAX Studio\bin",
        "$env:LOCALAPPDATA\Programs\Tabular Editor",
        "$env:ProgramFiles (x86)\Tabular Editor",
        "$env:USERPROFILE\.nuget\packages\microsoft.analysisservices.retail.amd64",
        "$env:USERPROFILE\.nuget\packages\microsoft.analysisservices.adomdclient.retail.amd64",
        "$env:USERPROFILE\.nuget\packages\microsoft.analysisservices.netcore.retail.amd64",
        "$env:USERPROFILE\.nuget\packages\microsoft.analysisservices.adomdclient.netcore.retail.amd64"
    )

    # Also check Microsoft Store Power BI Desktop package folder if accessible
    try {
        $storePkg = Get-AppxPackage -Name "Microsoft.MicrosoftPowerBIDesktop" -ErrorAction SilentlyContinue
        if ($storePkg -and $storePkg.InstallLocation) {
            $searchRoots += (Join-Path $storePkg.InstallLocation "bin")
        }
    } catch {}

    $needed = @{
        Core        = "Microsoft.AnalysisServices.Core.dll"
        TabularJson = "Microsoft.AnalysisServices.Tabular.Json.dll"
        Tabular     = "Microsoft.AnalysisServices.Tabular.dll"
        Adomd       = "Microsoft.AnalysisServices.AdomdClient.dll"
    }
    $isDesktopPs = ($PSVersionTable.PSEdition -eq "Desktop")
    $found = @{}

    foreach ($key in $needed.Keys) {
        $fileName = $needed[$key]
        foreach ($root in $searchRoots) {
            if (-not $root -or -not (Test-Path $root)) { continue }
            $candidates = @(Get-ChildItem -Path $root -Filter $fileName -Recurse -ErrorAction SilentlyContinue)
            if ($candidates.Count -eq 0) { continue }
            # On Windows PowerShell 5.1 (.NET Framework), strongly prefer net45 DLLs
            $preferred = $null
            if ($isDesktopPs) {
                $preferred = $candidates | Where-Object { $_.FullName -like "*\net45\*" } | Select-Object -First 1
            }
            if (-not $preferred) {
                $preferred = $candidates | Sort-Object LastWriteTime -Descending | Select-Object -First 1
            }
            if ($preferred) {
                $found[$key] = $preferred.FullName
                break
            }
        }
    }
    return $found
}

function Load-TomAssemblies {
    $dlls = Find-AnalysisServicesDlls
    if (-not $dlls.ContainsKey("Core") -or -not $dlls.ContainsKey("Tabular")) {
        throw "Could not find Microsoft.AnalysisServices.Tabular.dll / Core.dll. Run install_for_claude.ps1 to download Microsoft TOM & ADOMD.NET libraries."
    }

    # Load in strict dependency order via LoadFrom (handles side-by-side dependency resolution cleanly)
    $loadOrder = @("Core", "TabularJson", "Tabular", "Adomd")
    foreach ($k in $loadOrder) {
        if ($dlls.ContainsKey($k) -and $dlls[$k] -and (Test-Path $dlls[$k])) {
            $null = [System.Reflection.Assembly]::LoadFrom($dlls[$k])
        }
    }
    return $dlls
}

function Test-LocalPortOpen {
    param([int]$Port)
    foreach ($hostAddr in @("127.0.0.1", "::1")) {
        try {
            $ip = [System.Net.IPAddress]::Parse($hostAddr)
            $tcp = New-Object System.Net.Sockets.TcpClient($ip.AddressFamily)
            $async = $tcp.BeginConnect($ip, $Port, $null, $null)
            $connected = $async.AsyncWaitHandle.WaitOne(400, $false)
            if ($connected) {
                $tcp.EndConnect($async)
                $tcp.Close()
                return $true
            }
            $tcp.Close()
        } catch {
            continue
        }
    }
    return $false
}

function Get-ListeningPortsForPid {
    param([int]$TargetPid)
    $ports = @()
    # Method A: Native Windows PowerShell Get-NetTCPConnection (IPv4 + IPv6)
    try {
        $conns = Get-NetTCPConnection -OwningProcess $TargetPid -State Listen -ErrorAction Stop
        foreach ($c in $conns) {
            if ($c.LocalPort -gt 0 -and ($ports -notcontains [int]$c.LocalPort)) {
                $ports += [int]$c.LocalPort
            }
        }
    } catch {}

    # Method B: Fallback to netstat -ano if Get-NetTCPConnection unavailable
    if ($ports.Count -eq 0) {
        try {
            $lines = & netstat.exe -ano -p tcp 2>$null
            foreach ($line in $lines) {
                if ($line -match "LISTENING\s+$TargetPid\s*$") {
                    if ($line -match ":(\d+)\s+") {
                        $p = [int]$Matches[1]
                        if ($p -gt 0 -and ($ports -notcontains $p)) {
                            $ports += $p
                        }
                    }
                }
            }
        } catch {}
    }
    return $ports
}

function Discover-DesktopInstances {
    $instances = @()
    $seenPorts = @{}

    # Map PBIDesktop PIDs -> Window Title & optional .pbix path from command line
    $pbiByPid = @{}
    $pbiWindows = @()
    try {
        $pbiProcs = Get-CimInstance Win32_Process -Filter "Name='PBIDesktop.exe'" -ErrorAction SilentlyContinue
        foreach ($pp in $pbiProcs) {
            $procObj = Get-Process -Id $pp.ProcessId -ErrorAction SilentlyContinue
            $title = if ($procObj -and $procObj.MainWindowTitle) { $procObj.MainWindowTitle } else { "" }
            $pbixFromCmd = ""
            if ($pp.CommandLine -and $pp.CommandLine -match '"([^"]+\.pbix)"') {
                $pbixFromCmd = $Matches[1]
            }
            $pbiByPid[[int]$pp.ProcessId] = @{ title = $title; pbix_path = $pbixFromCmd }
            if ($title) { $pbiWindows += $title }
        }
    } catch {
        $pbiWindows = @(Get-Process -Name "PBIDesktop" -ErrorAction SilentlyContinue |
            Where-Object { $_.MainWindowTitle } |
            Select-Object -ExpandProperty MainWindowTitle)
    }

    # ------------------------------------------------------------------
    # PRIMARY METHOD: Directly inspect running msmdsrv.exe processes!
    # Works for ALL Power BI Desktop installs (Store, MSI/EXE, Custom, OneDrive)
    # ------------------------------------------------------------------
    try {
        $msmdProcs = Get-CimInstance Win32_Process -Filter "Name='msmdsrv.exe'" -ErrorAction SilentlyContinue
        foreach ($mp in $msmdProcs) {
            $workspace = ""
            $portFromFile = 0
            if ($mp.CommandLine -and $mp.CommandLine -match '-s\s+"([^"]+)"') {
                $workspace = $Matches[1]
                $portFile = Join-Path $workspace "msmdsrv.port.txt"
                if (Test-Path $portFile) {
                    try {
                        $raw = Get-Content -Path $portFile -Raw -ErrorAction Stop
                        $digits = ($raw -replace "[^0-9]", "").Trim()
                        if ($digits) { $portFromFile = [int]$digits }
                    } catch {}
                }
            }

            $ports = @(Get-ListeningPortsForPid -TargetPid ([int]$mp.ProcessId))
            if ($portFromFile -gt 0 -and ($ports -notcontains $portFromFile)) {
                $ports = @($portFromFile) + $ports
            }

            foreach ($port in $ports) {
                if ($port -le 0 -or $seenPorts.ContainsKey($port)) { continue }
                $seenPorts[$port] = $true

                $parentInfo = $pbiByPid[[int]$mp.ParentProcessId]
                $title = if ($parentInfo -and $parentInfo.title) {
                    $parentInfo.title
                } elseif ($pbiWindows.Count -gt 0) {
                    $pbiWindows[0]
                } else {
                    "Power BI Desktop (localhost:$port)"
                }
                $pbixPath = if ($parentInfo -and $parentInfo.pbix_path) { $parentInfo.pbix_path } else { "" }
                $installType = if ($workspace -like "*Store App*" -or $workspace -like "*WindowsApps*" -or $workspace -like "*Packages*") { "store" } else { "desktop" }

                $instances += @{
                    port           = $port
                    workspace_path = $workspace
                    window_title   = $title
                    install_type   = $installType
                    database_name  = ""
                    pbix_path      = $pbixPath
                }
                break
            }
        }
    } catch {}

    # Fallback via Get-Process (works even if Win32_Process CIM is restricted)
    try {
        $rawMsmd = Get-Process -Name "msmdsrv" -ErrorAction SilentlyContinue
        foreach ($rp in $rawMsmd) {
            $ports = @(Get-ListeningPortsForPid -TargetPid ([int]$rp.Id))
            foreach ($port in $ports) {
                if ($port -le 0 -or $seenPorts.ContainsKey($port)) { continue }
                $seenPorts[$port] = $true
                $title = if ($pbiWindows.Count -gt 0) { $pbiWindows[0] } else { "Power BI Desktop (localhost:$port)" }
                $instances += @{
                    port           = $port
                    workspace_path = ""
                    window_title   = $title
                    install_type   = "desktop"
                    database_name  = ""
                    pbix_path      = ""
                }
                break
            }
        }
    } catch {}

    # ------------------------------------------------------------------
    # SECONDARY METHOD: Scan all known AnalysisServicesWorkspaces paths
    # ------------------------------------------------------------------
    $portFiles = @()
    $candidateRoots = @(
        @{ Path = (Join-Path $env:LOCALAPPDATA "Microsoft\Power BI Desktop\AnalysisServicesWorkspaces"); Type = "desktop" },
        @{ Path = (Join-Path $env:USERPROFILE "Microsoft\Power BI Desktop Store App\AnalysisServicesWorkspaces"); Type = "store" }
    )

    $storePackages = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA "Packages") -Filter "Microsoft.MicrosoftPowerBIDesktop_*" -Directory -ErrorAction SilentlyContinue
    foreach ($pkg in $storePackages) {
        $candidateRoots += @{ Path = (Join-Path $pkg.FullName "LocalState\AnalysisServicesWorkspaces"); Type = "store" }
        $candidateRoots += @{ Path = (Join-Path $pkg.FullName "LocalCache\Local\Microsoft\Power BI Desktop Store App\AnalysisServicesWorkspaces"); Type = "store" }
    }

    foreach ($root in $candidateRoots) {
        if ($root.Path -and (Test-Path $root.Path)) {
            $portFiles += Get-ChildItem -Path $root.Path -Filter "msmdsrv.port.txt" -Recurse -ErrorAction SilentlyContinue |
                ForEach-Object { @{ File = $_; Type = $root.Type } }
        }
    }

    $idx = 0
    foreach ($entry in $portFiles) {
        try {
            $raw = Get-Content -Path $entry.File.FullName -Raw -ErrorAction Stop
            $digits = ($raw -replace "[^0-9]", "").Trim()
            if (-not $digits) { continue }
            $port = [int]$digits
            if ($seenPorts.ContainsKey($port)) { continue }

            if (-not (Test-LocalPortOpen -Port $port)) { continue }
            $seenPorts[$port] = $true

            $title = if ($idx -lt $pbiWindows.Count) { $pbiWindows[$idx] } else { "Power BI Desktop (localhost:$port)" }
            $idx++
            $instances += @{
                port           = $port
                workspace_path = $entry.File.Directory.Parent.FullName
                window_title   = $title
                install_type   = $entry.Type
                database_name  = ""
                pbix_path      = ""
            }
        } catch {
            continue
        }
    }
    return $instances
}

function Invoke-ExecuteDax {
    param(
        [int]$Port,
        [string]$DaxQuery,
        [int]$MaxRows = 500
    )
    $dlls = Load-TomAssemblies
    if (-not $dlls.ContainsKey("Adomd")) {
        throw "Microsoft.AnalysisServices.AdomdClient.dll not found. Run scripts\setup_windows.ps1."
    }

    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $conn = New-Object Microsoft.AnalysisServices.AdomdClient.AdomdConnection("Data Source=localhost:$Port")
    try {
        $conn.Open()
        $cmd = $conn.CreateCommand()
        $cmd.CommandText = $DaxQuery
        $cmd.CommandTimeout = 60
        $reader = $cmd.ExecuteReader()
        $columns = @()
        for ($i = 0; $i -lt $reader.FieldCount; $i++) {
            $columns += $reader.GetName($i)
        }
        $rows = @()
        $count = 0
        while ($reader.Read() -and $count -lt $MaxRows) {
            $rowObj = [ordered]@{}
            for ($i = 0; $i -lt $reader.FieldCount; $i++) {
                $val = $reader.GetValue($i)
                if ($val -is [System.DBNull]) {
                    $rowObj[$columns[$i]] = $null
                } elseif ($val -is [DateTime]) {
                    $rowObj[$columns[$i]] = $val.ToString("yyyy-MM-ddTHH:mm:ss")
                } else {
                    $rowObj[$columns[$i]] = $val
                }
            }
            $rows += $rowObj
            $count++
        }
        $reader.Close()
        $sw.Stop()
        return @{
            ok          = $true
            columns     = $columns
            rows        = $rows
            row_count   = $rows.Count
            duration_ms = $sw.ElapsedMilliseconds
        }
    } finally {
        if ($conn.State -eq "Open") { $conn.Close() }
    }
}

function Invoke-InspectModel {
    param([int]$Port)
    $null = Load-TomAssemblies
    $server = New-Object Microsoft.AnalysisServices.Tabular.Server
    try {
        $server.Connect("Data Source=localhost:$Port")
        if ($server.Databases.Count -eq 0) {
            throw "No semantic model database loaded on localhost:$Port"
        }
        $db = $server.Databases[0]
        $model = $db.Model

        $tablesOut = @()
        foreach ($tbl in $model.Tables) {
            # Skip Power BI auto-generated local date tables unless needed
            if ($tbl.Name -like "LocalDateTable_*" -or $tbl.Name -like "DateTableTemplate_*") {
                continue
            }
            $isCalc = $false
            $calcExpr = $null
            if ($tbl.Partitions.Count -gt 0 -and $tbl.Partitions[0].SourceType -eq "Calculated") {
                $isCalc = $true
                $calcExpr = $tbl.Partitions[0].Source.Expression
            }

            $colsOut = @()
            foreach ($col in $tbl.Columns) {
                if ($col.Type -eq "RowNumber") { continue }
                $isCalcCol = ($col.Type -eq "Calculated")
                $colExpr = if ($isCalcCol) { $col.Expression } else { $null }
                $colsOut += @{
                    name          = $col.Name
                    data_type     = $col.DataType.ToString()
                    is_hidden     = [bool]$col.IsHidden
                    is_key        = [bool]$col.IsKey
                    is_calculated = $isCalcCol
                    expression    = $colExpr
                    format_string = $col.FormatString
                    summarize_by  = $col.SummarizeBy.ToString()
                    description   = $col.Description
                }
            }

            $measOut = @()
            foreach ($m in $tbl.Measures) {
                $measOut += @{
                    name           = $m.Name
                    table          = $tbl.Name
                    expression     = $m.Expression
                    format_string  = $m.FormatString
                    display_folder = $m.DisplayFolder
                    description    = $m.Description
                    is_hidden      = [bool]$m.IsHidden
                }
            }

            $tablesOut += @{
                name          = $tbl.Name
                is_hidden     = [bool]$tbl.IsHidden
                is_calculated = $isCalc
                expression    = $calcExpr
                columns       = $colsOut
                measures      = $measOut
            }
        }

        $relsOut = @()
        foreach ($rel in $model.Relationships) {
            if ($rel -is [Microsoft.AnalysisServices.Tabular.SingleColumnRelationship]) {
                $relsOut += @{
                    name                     = $rel.Name
                    from_table               = $rel.FromTable.Name
                    from_column              = $rel.FromColumn.Name
                    to_table                 = $rel.ToTable.Name
                    to_column                = $rel.ToColumn.Name
                    is_active                = [bool]$rel.IsActive
                    cross_filtering_behavior = $rel.CrossFilteringBehavior.ToString()
                    from_cardinality         = $rel.FromCardinality.ToString()
                    to_cardinality           = $rel.ToCardinality.ToString()
                }
            }
        }

        return @{
            ok            = $true
            database_name = $db.Name
            port          = $Port
            tables        = $tablesOut
            relationships = $relsOut
        }
    } finally {
        if ($server.Connected) { $server.Disconnect() }
    }
}

function Invoke-ApplyModelChanges {
    param(
        [int]$Port,
        [psobject]$Changes
    )
    $null = Load-TomAssemblies
    $server = New-Object Microsoft.AnalysisServices.Tabular.Server
    $tablesCreated = @()
    $columnsCreated = @()
    $relsCreated = @()
    $measuresCreated = @()
    $warnings = @()

    try {
        $server.Connect("Data Source=localhost:$Port")
        $db = $server.Databases[0]
        $model = $db.Model

        # 1. Calculated Tables (including _Measures table and Date table)
        if ($Changes.calculated_tables) {
            foreach ($ct in $Changes.calculated_tables) {
                $existing = $model.Tables.Find($ct.name)
                if ($null -eq $existing) {
                    $newTbl = New-Object Microsoft.AnalysisServices.Tabular.Table
                    $newTbl.Name = $ct.name
                    if ($ct.mark_as_date_table) {
                        $newTbl.DataCategory = "Time"
                    }
                    $part = New-Object Microsoft.AnalysisServices.Tabular.Partition
                    $part.Name = $ct.name
                    $part.Mode = [Microsoft.AnalysisServices.Tabular.ModeType]::Import
                    $src = New-Object Microsoft.AnalysisServices.Tabular.CalculatedPartitionSource
                    $src.Expression = $ct.dax_expression
                    $part.Source = $src
                    $newTbl.Partitions.Add($part)
                    $model.Tables.Add($newTbl)
                    $tablesCreated += $ct.name
                } else {
                    if ($existing.Partitions.Count -gt 0 -and $existing.Partitions[0].SourceType -eq "Calculated") {
                        $existing.Partitions[0].Source.Expression = $ct.dax_expression
                        $tablesCreated += "$($ct.name) (updated)"
                    } else {
                        $warnings += "Table '$($ct.name)' already exists as a non-calculated table; skipped overwriting."
                    }
                }
            }
            # Persist tables first so Power BI materializes calculated table columns before relationships/measures
            $model.SaveChanges()
            $model.RequestRefresh([Microsoft.AnalysisServices.Tabular.RefreshType]::Calculate)
            $model.SaveChanges()

            # Mark date key column or hide placeholder column on _Measures tables
            foreach ($ct in $Changes.calculated_tables) {
                $tblRef = $model.Tables.Find($ct.name)
                if ($null -eq $tblRef) { continue }
                if ($ct.mark_as_date_table -and $ct.date_column) {
                    $dCol = $tblRef.Columns.Find($ct.date_column)
                    if ($dCol) { $dCol.IsKey = $true }
                }
                if ($ct.is_measures_table) {
                    foreach ($c in $tblRef.Columns) {
                        if ($c.Type -ne "RowNumber") { $c.IsHidden = $true }
                    }
                }
            }
            $model.SaveChanges()
        }

        # 2. Calculated Columns
        if ($Changes.calculated_columns) {
            foreach ($cc in $Changes.calculated_columns) {
                $tbl = $model.Tables.Find($cc.table)
                if ($null -eq $tbl) {
                    $warnings += "Skipped calculated column '$($cc.name)': table '$($cc.table)' not found."
                    continue
                }
                $col = $tbl.Columns.Find($cc.name)
                if ($null -eq $col) {
                    $col = New-Object Microsoft.AnalysisServices.Tabular.CalculatedColumn
                    $col.Name = $cc.name
                    $col.Expression = $cc.dax_expression
                    if ($cc.format_string) { $col.FormatString = $cc.format_string }
                    if ($cc.purpose) { $col.Description = $cc.purpose }
                    $tbl.Columns.Add($col)
                    $columnsCreated += "$($cc.table)[$($cc.name)]"
                } else {
                    if ($col.Type -eq "Calculated") {
                        $col.Expression = $cc.dax_expression
                        if ($cc.format_string) { $col.FormatString = $cc.format_string }
                        $columnsCreated += "$($cc.table)[$($cc.name)] (updated)"
                    }
                }
            }
            $model.SaveChanges()
        }

        # 3. Relationships
        if ($Changes.relationships) {
            foreach ($r in $Changes.relationships) {
                $fromTbl = $model.Tables.Find($r.from_table)
                $toTbl = $model.Tables.Find($r.to_table)
                if ($null -eq $fromTbl -or $null -eq $toTbl) {
                    $warnings += "Skipped relationship $($r.from_table)->$($r.to_table): table missing."
                    continue
                }
                $fromCol = $fromTbl.Columns.Find($r.from_column)
                $toCol = $toTbl.Columns.Find($r.to_column)
                if ($null -eq $fromCol -or $null -eq $toCol) {
                    $warnings += "Skipped relationship $($r.from_table)[$($r.from_column)]->$($r.to_table)[$($r.to_column)]: column missing."
                    continue
                }
                $dup = $model.Relationships | Where-Object {
                    $_ -is [Microsoft.AnalysisServices.Tabular.SingleColumnRelationship] -and
                    $_.FromColumn -eq $fromCol -and $_.ToColumn -eq $toCol
                }
                if ($dup) {
                    $warnings += "Relationship $($r.from_table)[$($r.from_column)]->$($r.to_table)[$($r.to_column)] already exists."
                    continue
                }
                $rel = New-Object Microsoft.AnalysisServices.Tabular.SingleColumnRelationship
                $rel.Name = [guid]::NewGuid().ToString()
                $rel.FromColumn = $fromCol
                $rel.ToColumn = $toCol
                $rel.IsActive = [bool]$r.is_active
                $rel.FromCardinality = [Microsoft.AnalysisServices.Tabular.RelationshipEndCardinality]::Many
                $rel.ToCardinality = [Microsoft.AnalysisServices.Tabular.RelationshipEndCardinality]::One
                if ($r.cross_filtering_behavior -eq "BothDirections") {
                    $rel.CrossFilteringBehavior = [Microsoft.AnalysisServices.Tabular.CrossFilteringBehavior]::BothDirections
                } else {
                    $rel.CrossFilteringBehavior = [Microsoft.AnalysisServices.Tabular.CrossFilteringBehavior]::OneDirection
                }
                $model.Relationships.Add($rel)
                $relsCreated += "$($r.from_table)[$($r.from_column)] -> $($r.to_table)[$($r.to_column)]"
            }
            $model.SaveChanges()
        }

        # 4. DAX Measures
        if ($Changes.measures) {
            foreach ($m in $Changes.measures) {
                $tbl = $model.Tables.Find($m.table)
                if ($null -eq $tbl) {
                    # Auto-create a clean _Measures holder table if requested table doesn't exist
                    $tbl = New-Object Microsoft.AnalysisServices.Tabular.Table
                    $tbl.Name = $m.table
                    $part = New-Object Microsoft.AnalysisServices.Tabular.Partition
                    $part.Name = $m.table
                    $part.Mode = [Microsoft.AnalysisServices.Tabular.ModeType]::Import
                    $src = New-Object Microsoft.AnalysisServices.Tabular.CalculatedPartitionSource
                    $src.Expression = 'ROW("_Placeholder", 1)'
                    $part.Source = $src
                    $tbl.Partitions.Add($part)
                    $model.Tables.Add($tbl)
                    $model.SaveChanges()
                    $model.RequestRefresh([Microsoft.AnalysisServices.Tabular.RefreshType]::Calculate)
                    $model.SaveChanges()
                    foreach ($c in $tbl.Columns) {
                        if ($c.Type -ne "RowNumber") { $c.IsHidden = $true }
                    }
                    $tablesCreated += $m.table
                }

                $meas = $tbl.Measures.Find($m.name)
                if ($null -eq $meas) {
                    $meas = New-Object Microsoft.AnalysisServices.Tabular.Measure
                    $meas.Name = $m.name
                    $tbl.Measures.Add($meas)
                    $measuresCreated += $m.name
                } else {
                    $measuresCreated += "$($m.name) (updated)"
                }
                $meas.Expression = $m.dax_expression
                if ($m.format_string) { $meas.FormatString = $m.format_string }
                if ($m.display_folder) { $meas.DisplayFolder = $m.display_folder }
                if ($m.business_definition) { $meas.Description = $m.business_definition }
            }
            $model.SaveChanges()
        }

        return @{
            ok                    = $true
            tables_created        = $tablesCreated
            columns_created       = $columnsCreated
            relationships_created = $relsCreated
            measures_created      = $measuresCreated
            warnings              = $warnings
        }
    } finally {
        if ($server.Connected) { $server.Disconnect() }
    }
}

function Test-FileLocked {
    param([string]$Path)
    if (-not (Test-Path $Path)) {
        return @{ ok = $true; exists = $false; locked = $false }
    }
    try {
        $stream = [System.IO.File]::Open($Path, "Open", "ReadWrite", "None")
        $stream.Close()
        return @{ ok = $true; exists = $true; locked = $false }
    } catch {
        return @{ ok = $true; exists = $true; locked = $true; message = $_.Exception.Message }
    }
}

try {
    $payload = Get-Content -Path $PayloadPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $action = $payload.action

    switch ($action) {
        "discover" {
            $inst = Discover-DesktopInstances
            Write-JsonResult @{ ok = $true; instances = $inst }
        }
        "inspect_model" {
            $res = Invoke-InspectModel -Port ([int]$payload.port)
            Write-JsonResult $res
        }
        "execute_dax" {
            $maxR = if ($payload.max_rows) { [int]$payload.max_rows } else { 500 }
            $res = Invoke-ExecuteDax -Port ([int]$payload.port) -DaxQuery $payload.dax -MaxRows $maxR
            Write-JsonResult $res
        }
        "apply_model_changes" {
            $res = Invoke-ApplyModelChanges -Port ([int]$payload.port) -Changes $payload.changes
            Write-JsonResult $res
        }
        "check_file_lock" {
            $res = Test-FileLocked -Path $payload.path
            Write-JsonResult $res
        }
        "open_pbix" {
            Start-Process -FilePath $payload.path
            Write-JsonResult @{ ok = $true; opened = $payload.path }
        }
        default {
            Write-JsonResult @{ ok = $false; error = "Unknown bridge action: $action" }
        }
    }
} catch {
    $msg = $_.Exception.Message
    if ($_.Exception.InnerException) {
        $msg = "$msg | Inner: $($_.Exception.InnerException.Message)"
    }
    Write-JsonResult @{
        ok    = $false
        error = $msg
        trace = $_.ScriptStackTrace
    }
    exit 1
}
