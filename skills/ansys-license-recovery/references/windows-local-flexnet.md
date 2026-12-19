# Windows local FlexNet implementation

This machine's local license endpoint is `1055@localhost`. `<Shared_Web_License_Server>` means the local vendor daemon is down; recover that local endpoint. Do not connect to or reconfigure remote license servers.

All paths, versions, service names, host IDs and adapters are discovered at runtime. Optional caller inputs: `$AnsysRoot`, `$FluentExe`, `$TargetVersion`, `$TargetFeature`, `$LicenseFile`, `$LicenseLog`, `$ProjectSlug`, `$RecoveryDir`.

## 0. Helper functions

Run this block first in the same PowerShell session, then run Inventory → Observe → Classify → Recover → Probe. It defines bounded `lmutil` execution and the license-log parser used by tests.

```powershell
function Invoke-LmUtil {
  param([string]$LmUtil, [string]$LmArgs, [int]$TimeoutSeconds = 30)
  if (-not $LmUtil) { throw 'BLOCKED: lmutil.exe was not discovered.' }
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  $psi.FileName = $LmUtil
  $psi.Arguments = $LmArgs
  $psi.UseShellExecute = $false
  $psi.RedirectStandardOutput = $true
  $psi.RedirectStandardError = $true
  $psi.CreateNoWindow = $true
  $proc = [System.Diagnostics.Process]::Start($psi)
  $outTask = $proc.StandardOutput.ReadToEndAsync()
  $errTask = $proc.StandardError.ReadToEndAsync()
  $finished = $proc.WaitForExit($TimeoutSeconds * 1000)
  if (-not $finished) {
    & taskkill.exe /PID $proc.Id /T /F | Out-Null
    $proc.WaitForExit(5000) | Out-Null
  }
  $stdout = if ($outTask.Wait(5000)) { $outTask.Result } else { '' }
  $stderr = if ($errTask.Wait(5000)) { $errTask.Result } else { '' }
  $lineList = @(($stdout + "`n" + $stderr) -split "`r?`n" | Where-Object { $_ -ne '' })
  $exitCode = if ($proc.HasExited) { $proc.ExitCode } else { $null }
  [pscustomobject]@{ ExitCode=$exitCode; TimedOut=(-not $finished); Output=$lineList }
}

function Get-LicenseLogEvidence {
  param([string]$LogPath, [string]$ServerHostid)
  $ServerHostid = ([string]$ServerHostid).ToLower()
  $state = [ordered]@{
    LogPath=$LogPath; ParseStatus='LOG_MISSING'; RelevantLines=@(); StartupBlock=@()
    WrongHostidInLog=$false; StartupHostidList=@(); StartupBindingPresent=$null
    SlogHostidList=@(); ServerInStartup=$null; ServerInSlog=$null; BindingInServerEnumeration=$false
    VdRestarts=$null; NoValidHostids=$false; ExitedInvalidHost=$false
  }
  if (-not $LogPath -or -not (Test-Path -LiteralPath $LogPath)) { return [pscustomobject]$state }
  $state.ParseStatus = 'OK'
  try {
    $tailLines = @(Get-Content -LiteralPath $LogPath -Tail 2000 -ErrorAction Stop)
    $state.RelevantLines = @($tailLines | Where-Object { $_ -notmatch 'Disabling \d+ licenses from feature' } | Select-Object -Last 400)
    $pattern = 'Wrong hostid on SERVER line|HostID of the License Server:|Number of VD restarts since LS startup:|No valid hostids|exited with status 25 \(Invalid host\)'
    $logMatches = @(Select-String -LiteralPath $LogPath -Pattern $pattern -Context 2,12 -ErrorAction Stop)
    foreach ($m in $logMatches) {
      $line = [string]$m.Line
      if ($line -match 'Wrong hostid on SERVER line') {
        $state.WrongHostidInLog = $true
        $raw = @($m.Context.PreContext) + @($line) + @($m.Context.PostContext)
        $state.StartupBlock = @($raw | Where-Object { $_ -notmatch 'Disabling \d+ licenses from feature' })
        $hostLine = $state.StartupBlock | Where-Object { $_ -match 'hostid is "' } | Select-Object -First 1
        $state.StartupHostidList = @()
        if ($hostLine -and $hostLine -match 'hostid is "([^"]+)"') {
          $state.StartupHostidList = @($Matches[1] -split '\s+' | Where-Object { $_ -match '^[0-9a-fA-F]{12}$' } | ForEach-Object { $_.ToLower() })
        }
      } elseif ($line -match 'HostID of the License Server:\s*"([^"]+)"') {
        $state.SlogHostidList = @($Matches[1] -split '\s+' | Where-Object { $_ -match '^[0-9a-fA-F]{12}$' } | ForEach-Object { $_.ToLower() })
      } elseif ($line -match 'Number of VD restarts since LS startup:\s*(\d+)') {
        $state.VdRestarts = [int]$Matches[1]
      } elseif ($line -match 'No valid hostids') {
        $state.NoValidHostids = $true
      } elseif ($line -match 'exited with status 25 \(Invalid host\)') {
        $state.ExitedInvalidHost = $true
      }
    }
    if ($ServerHostid) {
      if ($state.StartupHostidList.Count -gt 0) {
        $state.StartupBindingPresent = ($state.StartupHostidList -contains $ServerHostid)
        $state.ServerInStartup = ($state.StartupHostidList -contains $ServerHostid)
      }
      if ($state.SlogHostidList.Count -gt 0) {
        $state.ServerInSlog = ($state.SlogHostidList -contains $ServerHostid)
      }
    }
    $state.BindingInServerEnumeration = ($state.ServerInStartup -eq $true)
  } catch {
    $state.ParseStatus = 'LOG_READ_FAILED'
  }
  return [pscustomobject]$state
}
```

## 1. Inventory

Run from the project root. Evidence goes to `$RecoveryDir` when the parent supplied one, otherwise to `projects/$ProjectSlug/runs/<ProjectSlug>-license-<MMDD-HHmm>/`. Never write under the workspace `runs/` root. Do not persist or print license keys or feature contents.

```powershell
if (-not $RecoveryDir) {
  if (-not $ProjectSlug) {
    throw 'Pass $RecoveryDir or $ProjectSlug. License evidence goes to projects/<slug>/runs/<ProjectSlug>-license-<MMDD-HHmm>, never the workspace runs/ root.'
  }
  $recoveryName = "$ProjectSlug-license-$(Get-Date -Format 'MMdd-HHmm')"
  $RecoveryDir = Join-Path (Get-Location) ("projects\$ProjectSlug\runs\$recoveryName")
  if (Test-Path -LiteralPath $RecoveryDir) {
    $recoveryName = "$ProjectSlug-license-$(Get-Date -Format 'MMdd-HHmmss')"
    $RecoveryDir = Join-Path (Get-Location) ("projects\$ProjectSlug\runs\$recoveryName")
  }
  if (Test-Path -LiteralPath $RecoveryDir) { throw "Recovery directory already exists: $RecoveryDir" }
}
$runDir = [System.IO.Path]::GetFullPath($RecoveryDir)
$rootRuns = [System.IO.Path]::GetFullPath((Join-Path (Get-Location) 'runs'))
$underRootRuns = $runDir.Equals($rootRuns, [StringComparison]::OrdinalIgnoreCase) -or $runDir.StartsWith($rootRuns + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)
if ($underRootRuns) {
  throw "Refusing license evidence under the workspace runs/ root: $runDir"
}
New-Item -ItemType Directory -Path $runDir -Force | Out-Null

# Discover local ANSYS roots from caller input, AWP_ROOT* variables, standard locations and fixed drives.
$candidates = @()
if ($AnsysRoot) { $candidates += [string]$AnsysRoot }
foreach ($envName in @(Get-ChildItem Env: -ErrorAction SilentlyContinue | Where-Object { $_.Name -like 'AWP_ROOT*' } | Sort-Object Name | ForEach-Object { $_.Name })) {
  $value = [Environment]::GetEnvironmentVariable($envName)
  if ($value) { $candidates += $value.Trim('"') }
}
foreach ($pf in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:ProgramW6432)) {
  if ($pf) { $candidates += (Join-Path $pf 'ANSYS Inc') }
}
foreach ($drive in @([System.IO.DriveInfo]::GetDrives() | Where-Object { $_.DriveType -eq 'Fixed' -and $_.IsReady })) {
  foreach ($pfName in @('Program Files', 'Program Files (x86)')) {
    $candidates += (Join-Path ($drive.RootDirectory.FullName + $pfName) 'ANSYS Inc')
  }
}
$rootPaths = @()
foreach ($c in @($candidates | Where-Object { $_ } | Select-Object -Unique)) {
  $p = if ($c -match '\\v\d{3}(\\|$)') { $c -replace '\\v\d{3}.*$', '' } else { $c.TrimEnd('\') }
  if (-not (Test-Path -LiteralPath (Join-Path $p 'Shared Files'))) { continue }
  if ($rootPaths -notcontains $p) { $rootPaths += $p }
}
if ($rootPaths.Count -eq 0) { throw 'No local ANSYS root containing Shared Files was discovered.' }
$rootInfo = @()
foreach ($p in $rootPaths) {
  $fluentPaths = @(Get-ChildItem -Path (Join-Path $p 'v*\fluent\ntbin\win64\fluent.exe') -ErrorAction SilentlyContinue |
    Sort-Object FullName -Descending | ForEach-Object { $_.FullName })
  $maxVersion = 0
  foreach ($fp in $fluentPaths) {
    if ($fp -match '\\v(\d{3})\\') {
      $verNumber = [int]$Matches[1]
      if ($verNumber -gt $maxVersion) { $maxVersion = $verNumber }
    }
  }
  $rootInfo += [pscustomobject]@{ Root=$p; Fluents=$fluentPaths; MaxVersion=$maxVersion }
}
$TargetVersionToken = ''
if ($TargetVersion) {
  $TargetVersionToken = ([string]$TargetVersion -replace '[^0-9]', '')
  if ($TargetVersionToken.Length -eq 5 -and $TargetVersionToken.StartsWith('20')) { $TargetVersionToken = $TargetVersionToken.Substring(2) }
}
$Root = $null
$rootSelection = ''
if ($FluentExe) {
  $fFull = [System.IO.Path]::GetFullPath($FluentExe)
  $matchedRoot = $rootInfo | Where-Object { $fFull.StartsWith($_.Root + [string][IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase) } | Select-Object -First 1
  if ($matchedRoot) { $Root = $matchedRoot.Root; $rootSelection = 'explicit_fluent' }
}
if (-not $Root -and $TargetVersionToken) {
  $matchedVersionRoot = $rootInfo | Where-Object {
    @($_.Fluents | Where-Object { $_ -match ('\\v' + [regex]::Escape($TargetVersionToken) + '\\') }).Count -gt 0
  } | Select-Object -First 1
  if ($matchedVersionRoot) { $Root = $matchedVersionRoot.Root; $rootSelection = 'target_version' }
}
if (-not $Root) {
  $withFluent = @($rootInfo | Where-Object { $_.Fluents.Count -gt 0 } | Sort-Object MaxVersion -Descending)
  if ($withFluent.Count -gt 0) { $Root = $withFluent[0].Root; $rootSelection = 'newest_with_fluent' }
  else { $Root = $rootPaths[0]; $rootSelection = 'only_root' }
}
$RootAmbiguous = ($rootPaths.Count -gt 1)

$lmutilHits = @(Get-ChildItem -LiteralPath (Join-Path $Root 'Shared Files') -Recurse -File -Filter 'lmutil.exe' -ErrorAction SilentlyContinue)
$preferredLmutil = @($lmutilHits | Where-Object { $_.FullName -match '\\fnp\\winx64\\lmutil\.exe$' })
$LMUTIL = if ($preferredLmutil.Count -gt 0) { $preferredLmutil[0].FullName } elseif ($lmutilHits.Count -gt 0) { $lmutilHits[0].FullName } else { '' }
$VENDOR = 'ansyslmd'
$PORT = '1055@localhost'

# Discover the local license file; only SERVER/DAEMON/VENDOR/USE_SERVER header facts are persisted.
$licCandidates = @()
if ($LicenseFile) { $licCandidates += [string]$LicenseFile }
$envLic = [string]$env:ANSYSLMD_LICENSE_FILE
if ($envLic -and ($envLic -notmatch '@') -and (Test-Path -LiteralPath $envLic.Trim('"'))) { $licCandidates += $envLic.Trim('"') }
$licDir = Join-Path $Root 'Shared Files\Licensing\license_files'
if (Test-Path -LiteralPath $licDir) {
  $licCandidates += @(Get-ChildItem -LiteralPath $licDir -File -Filter '*.lic' -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
}
$licOptions = @()
foreach ($lc in @($licCandidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -Unique)) {
  $head = @(Get-Content -LiteralPath $lc -TotalCount 25 -ErrorAction SilentlyContinue)
  $sline = $head | Where-Object { $_ -match '^\s*SERVER\s' } | Select-Object -First 1
  if (-not $sline) { continue }
  $lHost = if ($sline -match '^\s*SERVER\s+(\S+)\s+') { $Matches[1] } else { '' }
  $lHostId = if ($sline -match '^\s*SERVER\s+\S+\s+([0-9a-fA-F]{12})') { $Matches[1].ToLower() } else { '' }
  $lPort = if ($sline -match '^\s*SERVER\s+\S+\s+[0-9a-fA-F]{12}\s+(\d+)') { [int]$Matches[1] } else { 0 }
  $hasVendor = [bool]($head | Where-Object { $_ -match '^\s*(VENDOR|DAEMON)\s+ansyslmd\b' } | Select-Object -First 1)
  $useServer = [bool]($head | Where-Object { $_ -match '^\s*USE_SERVER\s*$' } | Select-Object -First 1)
  $licOptions += [pscustomobject]@{ Path=$lc; Hostname=$lHost; HostId=$lHostId; Port=$lPort; VendorAnsyslmd=$hasVendor; UseServer=$useServer }
}
$localLic = @($licOptions | Where-Object { $_.Port -eq 1055 })
$licenseAmbiguous = ($localLic.Count -gt 1)
$selectedLic = if ($localLic.Count -ge 1) { $localLic | Sort-Object Path | Select-Object -First 1 } elseif ($licOptions.Count -ge 1) { $licOptions | Sort-Object Path | Select-Object -First 1 } else { $null }
$LIC = if ($selectedLic) { $selectedLic.Path } else { '' }
$SERVER_HOSTID = if ($selectedLic) { $selectedLic.HostId } else { '' }
$SERVER_PORT = if ($selectedLic) { $selectedLic.Port } else { 0 }
$ENDPOINT_VALID = ($selectedLic -ne $null -and -not $licenseAmbiguous -and $selectedLic.Port -eq 1055 -and $selectedLic.VendorAnsyslmd)

# Discover the local service by executable path, not by a fixed display name.
$serviceCandidates = @(Get-CimInstance Win32_Service -ErrorAction SilentlyContinue | Where-Object {
  ($_.PathName -match '(?i)lmgrd\.exe' -and $_.PathName -match '(?i)ANSYS') -or ($_.DisplayName -match '(?i)ANSYS.*License Manager')
})
$sharedRoot = Join-Path $Root 'Shared Files'
$preferredService = @($serviceCandidates | Where-Object { $_.PathName -and $_.PathName -match [regex]::Escape($sharedRoot) })
$serviceChoice = if ($preferredService.Count -gt 0) { $preferredService[0] } elseif ($serviceCandidates.Count -gt 0) { $serviceCandidates[0] } else { $null }
$SERVICE = if ($serviceChoice) { $serviceChoice.Name } else { '' }
$serviceNames = @($serviceCandidates | ForEach-Object { $_.Name })
$serviceAmbiguous = ($serviceCandidates.Count -gt 1)
$SERVICE_PID = if ($serviceChoice -and $serviceChoice.ProcessId) { [int]$serviceChoice.ProcessId } else { 0 }

# Discover the license log from explicit input, service command line or standard locations.
$logCandidates = @()
if ($LicenseLog) { $logCandidates += [string]$LicenseLog }
if ($serviceChoice -and $serviceChoice.PathName -match '(?i)(?:^|\s)-l\s+"?([^"]+)"?') { $logCandidates += $Matches[1] }
$programData = if ($env:ProgramData) { $env:ProgramData } else { 'C:\ProgramData' }
$logCandidates += (Join-Path $programData 'AnsysLmd\license.log')
if ($env:SystemDrive) { $logCandidates += (Join-Path $env:SystemDrive 'ProgramData\AnsysLmd\license.log') }
$existingLog = @($logCandidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) })
$LOG = if ($existingLog.Count -gt 0) { $existingLog[0] } else { @($logCandidates | Select-Object -First 1)[0] }

$fluentCandidates = @()
if ($FluentExe -and (Test-Path -LiteralPath $FluentExe)) { $fluentCandidates += [System.IO.Path]::GetFullPath($FluentExe) }
$discoveredFluents = @(Get-ChildItem -Path (Join-Path $Root 'v*\fluent\ntbin\win64\fluent.exe') -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object { $_.FullName })
if ($TargetVersionToken) {
  $fluentCandidates += @($discoveredFluents | Where-Object { $_ -match ('\\v' + [regex]::Escape($TargetVersionToken) + '\\') })
}
$fluentCandidates += $discoveredFluents
$FLUENT = @($fluentCandidates | Where-Object { $_ } | Select-Object -Unique | Select-Object -First 1)[0]
if (-not $FLUENT) { throw 'No Fluent executable was discovered; pass $FluentExe or install ANSYS.' }
$FLUENT_VERSION = if (Test-Path -LiteralPath $FLUENT) { (Get-Item -LiteralPath $FLUENT).VersionInfo.FileVersion } else { $null }

$clientEndpoint = [string]$env:ANSYSLMD_LICENSE_FILE
$ignoredClientEndpoint = ''
if ($clientEndpoint -and $clientEndpoint -notmatch '(?i)@(localhost|127\.0\.0\.1)(:|$)') { $ignoredClientEndpoint = $clientEndpoint }
$env:ANSYSLMD_LICENSE_FILE = $PORT

[pscustomobject]@{
  Root=$Root; RootCandidates=$rootPaths; RootAmbiguous=$RootAmbiguous; RootSelection=$rootSelection
  TargetVersion=$TargetVersion; ResolvedTargetVersionToken=$TargetVersionToken
  Lmutil=$LMUTIL; Lic=$LIC; LicCandidates=$licOptions; LicenseAmbiguous=$licenseAmbiguous
  ServerHostid=$SERVER_HOSTID; ServerPort=$SERVER_PORT; EndpointValid=$ENDPOINT_VALID
  Log=$LOG; LogExists=(Test-Path -LiteralPath $LOG); LicenseLogInput=$LicenseLog
  Service=$SERVICE; ServiceCandidates=$serviceNames; ServiceAmbiguous=$serviceAmbiguous; ServiceProcessId=$SERVICE_PID
  Port=$PORT; Vendor=$VENDOR; Fluent=$FLUENT; FluentVersion=$FLUENT_VERSION
  Hostname=$env:COMPUTERNAME; IgnoredClientEndpoint=$ignoredClientEndpoint
  CapturedAt=(Get-Date -Format o)
} | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $runDir 'inventory.json') -Encoding UTF8
```

Read the license file only far enough to verify `SERVER`, `VENDOR/DAEMON` and `USE_SERVER`; never persist keys or feature lines. If the discovered license port is not `1055`, the local vendor line is missing, or multiple local `1055` license files make selection ambiguous, return `PORT_MISMATCH`/`ENDPOINT_CONFIG_MISMATCH → BLOCKED` before any recovery; do not edit the license file or port.

**Complete:** inventory paths exist, service/endpoint/vendor match a local license configuration, and `inventory.json` contains no license content.

## 2. Status and integrity

```powershell
$env:ANSYSLMD_LICENSE_FILE = $PORT
if (-not (Get-Command Invoke-LmUtil -ErrorAction SilentlyContinue) -or -not (Get-Command Get-LicenseLogEvidence -ErrorAction SilentlyContinue)) { throw 'BLOCKED: run the Helper functions block first.' }
if (-not $LMUTIL) { throw 'BLOCKED: lmutil.exe was not discovered under the local ANSYS root.' }
$lmstatRun = Invoke-LmUtil -LmUtil $LMUTIL -LmArgs ("lmstat -a -c " + $PORT) -TimeoutSeconds 60
$stat = @($lmstatRun.Output)
$stat | Set-Content -LiteralPath (Join-Path $runDir 'lmstat.txt') -Encoding UTF8

$svc = if ($SERVICE) { Get-Service -Name $SERVICE -ErrorAction SilentlyContinue } else { $null }
$svcCim = if ($SERVICE) { Get-CimInstance Win32_Service -Filter ("Name='" + $SERVICE.Replace("'", "''") + "'") -ErrorAction SilentlyContinue } else { $null }
$scQc = if ($SERVICE) { @(& sc.exe qc $SERVICE 2>&1) } else { @() }
$scQc | Set-Content -LiteralPath (Join-Path $runDir 'sc-qc.txt') -Encoding UTF8
$scQcText = $scQc -join "`n"
$serviceDelayed = [bool]($scQcText -match 'DELAYED|AUTO_START\s+\(DELAYED\)')
$serviceStatus = if ($svc) { $svc.Status.ToString() } else { 'Unknown' }
$serviceStartType = if ($svc) { $svc.StartType.ToString() } else { 'Unknown' }
$servicePath = if ($svcCim) { $svcCim.PathName } else { $null }
[pscustomobject]@{
  Name=$SERVICE; Status=$serviceStatus; StartType=$serviceStartType;
  DelayedAutoStart=$serviceDelayed; PathName=$servicePath
} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runDir 'service.json') -Encoding UTF8

$procList = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match 'lmgrd|ansyslmd' } | Select-Object ProcessName,Id)
$procList | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runDir 'processes.json') -Encoding UTF8
$listener = @(Get-NetTCPConnection -LocalPort 1055 -State Listen -ErrorAction SilentlyContinue | Select-Object LocalAddress,LocalPort,OwningProcess)
$listener | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runDir 'port-1055-listeners.json') -Encoding UTF8
$listenerPids = @($listener | ForEach-Object { [int]$_.OwningProcess } | Select-Object -Unique)
$portListening = ($listener.Count -gt 0)
$serviceMatchesListener = $null
if ($SERVICE_PID -and $SERVICE_PID -gt 0 -and $listenerPids.Count -gt 0) {
  $lmgrdProcs = @(Get-CimInstance Win32_Process -Filter "Name='lmgrd.exe'" -ErrorAction SilentlyContinue | Select-Object ProcessId,ParentProcessId)
  $serviceMatchesListener = $false
  foreach ($ownerPid in $listenerPids) {
    $cursorPid = [int]$ownerPid
    for ($depth = 0; $depth -lt 5 -and $cursorPid -gt 0; $depth++) {
      if ($cursorPid -eq [int]$SERVICE_PID) { $serviceMatchesListener = $true; break }
      $procRow = $lmgrdProcs | Where-Object { $_.ProcessId -eq $cursorPid } | Select-Object -First 1
      if (-not $procRow) { break }
      $cursorPid = [int]$procRow.ParentProcessId
    }
    if ($serviceMatchesListener) { break }
  }
}

$hostRun = Invoke-LmUtil -LmUtil $LMUTIL -LmArgs 'lmhostid -ether' -TimeoutSeconds 30
$hRaw = @($hostRun.Output)
$hRaw | Set-Content -LiteralPath (Join-Path $runDir 'lmhostid.txt') -Encoding UTF8
$hText = $hRaw -join "`n"
$hostid = ''
if ($hText -match '"([0-9a-fA-F]{12})"') { $hostid = $Matches[1].ToLower() }
elseif ($hText -match '(?<![0-9a-fA-F])([0-9a-fA-F]{12})(?![0-9a-fA-F])') { $hostid = $Matches[1].ToLower() }
$serverLine = $null
if ($LIC -and (Test-Path -LiteralPath $LIC)) {
  $serverLine = Get-Content -LiteralPath $LIC -TotalCount 25 -ErrorAction SilentlyContinue | Where-Object { $_ -match '^\s*SERVER\s' } | Select-Object -First 1
}
$serverHostid = ''
$serverPort = 0
if ($serverLine -and $serverLine -match '^\s*SERVER\s+\S+\s+([0-9a-fA-F]{12})\s+(\d+)') {
  $serverHostid = $Matches[1].ToLower()
  $serverPort = [int]$Matches[2]
}
$hostidMatch = ($hostid -ne '' -and $serverHostid -ne '' -and $hostid -eq $serverHostid)
$endpointValid = ($ENDPOINT_VALID -eq $true -and $serverPort -eq 1055 -and $serverHostid -ne '')
Write-Output ("HOSTID_LOCAL=$hostid SERVER=$serverHostid MATCH=$hostidMatch PORT=" + $serverPort + " ENDPOINT_VALID=" + $endpointValid)

$adapters = @(Get-NetAdapter -IncludeHidden -ErrorAction SilentlyContinue | ForEach-Object {
  $mac = if ($_.MacAddress) { ($_.MacAddress -replace '[^0-9A-Fa-f]', '').ToLower() } else { '' }
  $matchesLocal = ($mac -ne '' -and $mac -eq $hostid)
  $matchesServer = ($mac -ne '' -and $mac -eq $serverHostid)
  [pscustomobject]@{ Name=$_.Name; InterfaceDescription=$_.InterfaceDescription; Mac=$mac; Status=$_.Status.ToString(); MatchesLocal=$matchesLocal; MatchesServer=$matchesServer; MatchesHostId=($matchesLocal -or $matchesServer) }
})
$adapters | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $runDir 'adapters.json') -Encoding UTF8
$matchingAdapters = @($adapters | Where-Object { $_.MatchesHostId } | ForEach-Object { $_.InterfaceDescription })

$logEvidence = Get-LicenseLogEvidence -LogPath $LOG -ServerHostid $serverHostid
$logParseStatus = $logEvidence.ParseStatus
$logRelevant = @($logEvidence.RelevantLines)
$logRelevant | Set-Content -LiteralPath (Join-Path $runDir 'license-log-relevant.txt') -Encoding UTF8
if ($logEvidence.WrongHostidInLog) {
  @($logEvidence.StartupBlock) | Set-Content -LiteralPath (Join-Path $runDir 'license-startup-diagnostic.txt') -Encoding UTF8
}
$startupHostidList = @($logEvidence.StartupHostidList)
$startupBindingPresent = $logEvidence.StartupBindingPresent
$slogHostidList = @($logEvidence.SlogHostidList)
$serverInStartup = $logEvidence.ServerInStartup
$serverInSlog = $logEvidence.ServerInSlog
# Only the current failed startup's enumeration list may classify a non-Ethernet Host ID.
$bindingInServerEnumeration = $logEvidence.BindingInServerEnumeration
$hostidEvidenceComplete = ((-not $hostRun.TimedOut) -and ($hostRun.ExitCode -eq 0) -and $hostid -ne '' -and $serverHostid -ne '')
$lmstatEvidenceOk = ((-not $lmstatRun.TimedOut) -and ($lmstatRun.ExitCode -eq 0) -and ($stat.Count -gt 0))
$vdRestarts = $logEvidence.VdRestarts
$noValidHostids = $logEvidence.NoValidHostids
$exitedInvalidHost = $logEvidence.ExitedInvalidHost

$integrityFindings = @()
$integrityPaths = @($LMUTIL)
$lmgrdExe = Get-ChildItem -LiteralPath (Join-Path $Root 'Shared Files') -Recurse -File -Filter 'lmgrd.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
$vdExe = Get-ChildItem -LiteralPath (Join-Path $Root 'Shared Files') -Recurse -File -Filter 'ansyslmd.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
if ($lmgrdExe) { $integrityPaths += $lmgrdExe.FullName }
if ($vdExe) { $integrityPaths += $vdExe.FullName }
foreach ($ip in @($integrityPaths | Where-Object { $_ })) {
  $sigStatus = 'UNKNOWN'
  $sigMessage = ''
  $sigSubject = ''
  try {
    $sig = Get-AuthenticodeSignature -LiteralPath $ip -ErrorAction Stop
    $sigStatus = $sig.Status.ToString()
    $sigMessage = $sig.StatusMessage
    if ($sig.SignerCertificate) { $sigSubject = $sig.SignerCertificate.Subject }
  } catch {
    $sigStatus = 'UNKNOWN'
    $sigMessage = $_.Exception.Message
  }
  $sha = ''
  try { $sha = (Get-FileHash -LiteralPath $ip -Algorithm SHA256 -ErrorAction Stop).Hash } catch {}
  $integrityFindings += [pscustomobject]@{ Path=$ip; Sha256=$sha; SignatureStatus=$sigStatus; StatusMessage=$sigMessage; SignerSubject=$sigSubject }
}
$licSha = ''
if ($LIC -and (Test-Path -LiteralPath $LIC)) { try { $licSha = (Get-FileHash -LiteralPath $LIC -Algorithm SHA256 -ErrorAction Stop).Hash } catch {} }
$validCount = @($integrityFindings | Where-Object { $_.SignatureStatus -eq 'Valid' }).Count
$riskCount = @($integrityFindings | Where-Object { $_.SignatureStatus -in @('HashMismatch','NotTrusted','NotSigned') }).Count
$integrityCompliance = if ($integrityFindings.Count -eq 0) { 'UNKNOWN' }
  elseif ($riskCount -gt 0) { 'RISK' }
  elseif ($validCount -eq $integrityFindings.Count) { 'PASS' }
  else { 'UNKNOWN' }
[pscustomobject]@{
  CheckedAt=(Get-Date -Format o); Compliance=$integrityCompliance; Binaries=$integrityFindings
  LicenseFile=[pscustomobject]@{ Path=$LIC; Sha256=$licSha; ContentPersisted=$false }
} | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $runDir 'integrity.json') -Encoding UTF8

$environmentEvents = @()
try {
  $evSince = (Get-Date).AddHours(-6)
  $environmentEvents = @(Get-WinEvent -FilterHashtable @{ LogName='System'; StartTime=$evSince } -ErrorAction SilentlyContinue |
    Where-Object { $_.ProviderName -match 'Kernel-Power|Service Control Manager|Netwtw|WLAN|NDIS' -or $_.Id -in 1,42,107,566,567,7036,7040,7000,7001 } |
    Sort-Object TimeCreated | Select-Object -Last 60 |
    ForEach-Object { [pscustomobject]@{ TimeCreated=$_.TimeCreated.ToString('o'); ProviderName=$_.ProviderName; Id=$_.Id } })
} catch {}
$lastBoot = $null
try { $lastBoot = (Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToString('o') } catch {}
$lmstatText = $stat -join "`n"
$lmgrdUpNow = [bool]($lmstatText -match 'license server UP')
$daemonUpNow = [bool]($lmstatText -match 'ansyslmd:\s*UP')
$hostDiagnosis = if (-not $lmstatEvidenceOk) { 'LMSTAT_EVIDENCE_UNAVAILABLE' }
  elseif (-not $hostidEvidenceComplete) { 'HOSTID_EVIDENCE_UNAVAILABLE' }
  elseif (-not $hostidMatch -and $bindingInServerEnumeration) { 'HOSTID_TYPE_UNSUPPORTED' }
  elseif (-not $hostidMatch) { 'HOSTID_BINDING_MISMATCH' }
  elseif (-not $endpointValid) { 'ENDPOINT_CONFIG_MISMATCH' }
  elseif (-not $lmgrdUpNow) { 'SERVICE_DOWN' }
  elseif ($daemonUpNow) { 'ONLINE' }
  elseif ($startupBindingPresent -eq $false) { 'STARTUP_HOSTID_ENUMERATION_GAP' }
  else { 'NO_STARTUP_HOSTID_MISMATCH_OBSERVED' }
[pscustomobject]@{
  Hostname=$env:COMPUTERNAME; LastBootUpTime=$lastBoot; CapturedAt=(Get-Date -Format o)
  HostidLocal=$hostid; ServerHostid=$serverHostid; HostidMatch=$hostidMatch
  LmgrdUpNow=$lmgrdUpNow; DaemonUpNow=$daemonUpNow; ServerPort=$serverPort; EndpointValid=$endpointValid
  PortListening=$portListening; ListenerOwnerProcessIds=$listenerPids
  ServiceProcessId=$SERVICE_PID; ServiceMatchesListener=$serviceMatchesListener; ServiceAmbiguous=$serviceAmbiguous
  MatchingAdapters=$matchingAdapters
  StartupHostidList=$startupHostidList; StartupBindingPresent=$startupBindingPresent
  SlogHostidList=$slogHostidList; ServerInStartup=$serverInStartup; ServerInSlog=$serverInSlog
  BindingInServerEnumeration=$bindingInServerEnumeration; LogParseStatus=$logParseStatus
  HostidEvidenceComplete=$hostidEvidenceComplete; LmstatEvidenceOk=$lmstatEvidenceOk
  LmstatTimedOut=$lmstatRun.TimedOut; LmstatExitCode=$lmstatRun.ExitCode; LmhostidTimedOut=$hostRun.TimedOut
  WrongHostidInLog=$logEvidence.WrongHostidInLog; NoValidHostids=$noValidHostids; ExitedInvalidHost=$exitedInvalidHost
  VdRestarts=$vdRestarts; ServiceDelayed=$serviceDelayed
  RecentSystemEvents=$environmentEvents; Diagnosis=$hostDiagnosis
} | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $runDir 'host-environment.json') -Encoding UTF8
$FEATURE = if ($TargetFeature) { [string]$TargetFeature } else { 'cfd_base' }
```

Confirm the actual target feature from this product's `OUT/IN` log lines; the first alphabetic `cfd*` feature is not proof. Keep `integrity_compliance` separate from functional recovery.

## 3. Classify

```powershell
$text = (@(Get-Content -LiteralPath (Join-Path $runDir 'lmstat.txt'))) -join "`n"
$lmgrdUp  = [bool]($text -match 'license server UP')
$daemonUp = [bool]($text -match 'ansyslmd:\s*UP')
$hostErr  = [bool]($text -match 'No valid hostids|Invalid host|Wrong hostid')
$netErr   = [bool]($text -match 'Network connect to THIS_HOST failed|\(-95,\d+\)')
$endpointVar = Get-Variable -Name endpointValid -ErrorAction SilentlyContinue
$endpointOk = if ($null -eq $endpointVar) { $true } else { [bool]$endpointVar.Value }
$bindingVar = Get-Variable -Name bindingInServerEnumeration -ErrorAction SilentlyContinue
$bindingSeen = ($null -ne $bindingVar -and $bindingVar.Value -eq $true)
$lmstatOkVar = Get-Variable -Name lmstatEvidenceOk -ErrorAction SilentlyContinue
$lmstatOk = if ($null -eq $lmstatOkVar) { $true } else { [bool]$lmstatOkVar.Value }
$hostidKnownVar = Get-Variable -Name hostidEvidenceComplete -ErrorAction SilentlyContinue
$hostidKnown = if ($null -eq $hostidKnownVar) { $true } else { [bool]$hostidKnownVar.Value }
$BRANCH = if (-not $lmstatOk) { 'UNKNOWN' }
          elseif (-not $hostidKnown) { 'UNKNOWN' }
          elseif (-not $hostidMatch -and -not $bindingSeen) { 'HOSTID_MISMATCH' }
          elseif (-not $endpointOk) { 'UNKNOWN' }
          elseif (-not $hostidMatch) { 'UNKNOWN' }
          elseif (-not $lmgrdUp) { 'SERVICE_DOWN' }
          elseif ($daemonUp) { 'ONLINE' }
          elseif ($hostErr -or $netErr) { 'DAEMON_EXITED' }
          else { 'UNKNOWN' }
$startupVar = Get-Variable -Name startupBindingPresent -ErrorAction SilentlyContinue
$startupGap = ($null -ne $startupVar -and $startupVar.Value -eq $false)
$diagnosis = if (-not $lmstatOk) { 'LMSTAT_EVIDENCE_UNAVAILABLE' }
  elseif (-not $hostidKnown) { 'HOSTID_EVIDENCE_UNAVAILABLE' }
  elseif (-not $hostidMatch -and $bindingSeen) { 'HOSTID_TYPE_UNSUPPORTED' }
  elseif (-not $hostidMatch) { 'HOSTID_BINDING_MISMATCH' }
  elseif (-not $endpointOk) { 'ENDPOINT_CONFIG_MISMATCH' }
  elseif ($BRANCH -eq 'ONLINE') { 'ONLINE' }
  elseif ($BRANCH -eq 'SERVICE_DOWN') { 'SERVICE_DOWN' }
  elseif ($startupGap) { 'STARTUP_HOSTID_ENUMERATION_GAP' }
  elseif ($BRANCH -eq 'DAEMON_EXITED') { 'VENDOR_DAEMON_EXITED' }
  else { 'UNKNOWN' }
[pscustomobject]@{ Branch=$BRANCH; Diagnosis=$diagnosis; HostidMatch=$hostidMatch; LmgrdUp=$lmgrdUp; DaemonUp=$daemonUp; HostErr=$hostErr; NetErr=$netErr; CheckedAt=(Get-Date -Format o) } |
  ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runDir 'classification.json') -Encoding UTF8
Write-Output ("BRANCH=" + $BRANCH + " HOSTID_MATCH=" + $hostidMatch + " DIAGNOSIS=" + $diagnosis)
```

| Branch | Action |
|---|---|
| `ONLINE` | probe |
| `DAEMON_EXITED` | one authorized local reread if current Host ID matches and endpoint is valid, then classify once |
| `SERVICE_DOWN` | obtain authorization before service start; then classify once |
| `HOSTID_MISMATCH` | BLOCK; current binding is not in local enumeration; do not reread |
| `UNKNOWN` or integrity risk | preserve evidence; report separately; do not loop |

Additional diagnosis rules:

- `STARTUP_HOSTID_ENUMERATION_GAP`: current `lmhostid -ether` matches the `SERVER` binding, but the last daemon startup log's enumeration list omitted it (for example, only Bluetooth/Wi-Fi Direct adapters were present); branch remains `DAEMON_EXITED` when the daemon is down. Historical log evidence is not reported as a current gap while `DaemonUpNow=true`.
- `HOSTID_TYPE_UNSUPPORTED`: current `lmhostid -ether` does not match, but the current failed startup's enumeration list contains the binding; branch is `UNKNOWN`, not `HOSTID_MISMATCH`. Historical `@ansyslmd-SLOG@` lists are retained only as evidence and do not downgrade a current mismatch.
- `ENDPOINT_CONFIG_MISMATCH`: license port is not `1055`, vendor line missing, or multiple local `1055` license files are ambiguous; branch is `UNKNOWN`/blocked before recovery.
- `HOSTID_EVIDENCE_UNAVAILABLE` / `LMSTAT_EVIDENCE_UNAVAILABLE`: bounded `lmhostid`, `lmstat`, or `lmstat` exit evidence is missing/timed out; branch is `UNKNOWN`, not `HOSTID_MISMATCH`/`SERVICE_DOWN`.
- `LogParseStatus`: `OK`, `LOG_MISSING`, or `LOG_READ_FAILED`; missing/unreadable log leaves related fields `null`/`UNKNOWN`.
- `ServiceMatchesListener`: `true` when a `1055` listener PID is the selected service PID or one of its `lmgrd.exe` descendants; currently healthy machines may show a child `lmgrd` owning `1055`.
- `LmstatTimedOut` / `LmhostidTimedOut`: bounded `Invoke-LmUtil` exceeded its timeout; only that child process tree was terminated.

## 4. Minimal recovery

```powershell
if (-not (Get-Command Invoke-LmUtil -ErrorAction SilentlyContinue)) { throw 'BLOCKED: run the Helper functions block first so Invoke-LmUtil is defined.' }
if ($BRANCH -ne 'DAEMON_EXITED') {
  Write-Output ("RECOVERY_SKIPPED branch=" + $BRANCH)
} elseif (-not $ENDPOINT_VALID -or -not $hostidMatch) {
  Write-Output ("RECOVERY_BLOCKED branch=" + $BRANCH + " endpoint_valid=" + $ENDPOINT_VALID + " hostid_match=" + $hostidMatch)
} else {
  $rereadRun = Invoke-LmUtil -LmUtil $LMUTIL -LmArgs ("lmreread -c " + $PORT + " -vendor " + $VENDOR) -TimeoutSeconds 30
  $rereadRun.Output | Set-Content -LiteralPath (Join-Path $runDir 'lmreread.txt') -Encoding UTF8
  $rereadRun.Output | ForEach-Object { Write-Output $_ }
  if ($rereadRun.TimedOut) { Write-Output 'REREAD_TIMED_OUT=True' }
  Start-Sleep -Seconds 3
  $afterRun = Invoke-LmUtil -LmUtil $LMUTIL -LmArgs ("lmstat -a -c " + $PORT) -TimeoutSeconds 60
  $after = @($afterRun.Output)
  $after | Set-Content -LiteralPath (Join-Path $runDir 'lmstat-after-reread.txt') -Encoding UTF8
  $after | Where-Object { $_ -match 'license server|ansyslmd:|cfd_base|Network connect|Invalid host|No valid hostids' } | Select-Object -First 12
  if ($LOG -and (Test-Path -LiteralPath $LOG)) {
    Get-Content -LiteralPath $LOG -Tail 100 | Where-Object { $_ -notmatch 'Disabling \d+ licenses from feature' } |
      Set-Content -LiteralPath (Join-Path $runDir 'license-log-post-reread.txt') -Encoding UTF8
  }
}
```

Run reread once. Timeouts and non-ONLINE results return to status collection; do not loop. Service start/restart and prevention changes require explicit authorization and `recurrence.md`. If the discovered license port is not `1055`, `EndpointValid` is false or multiple local license files are ambiguous, return `PORT_MISMATCH`/`ENDPOINT_CONFIG_MISMATCH → BLOCKED`; do not use `lmreread` or edit the license file.

## 5. Bounded Fluent probe

```powershell
$probeBranch = Get-Variable -Name BRANCH -ValueOnly -ErrorAction SilentlyContinue
$probeEndpoint = Get-Variable -Name endpointValid -ValueOnly -ErrorAction SilentlyContinue
if (($probeBranch -and $probeBranch -ne 'ONLINE') -or $probeEndpoint -eq $false) {
  Write-Output ("PROBE_SKIPPED branch=" + $probeBranch + " endpoint_valid=" + $probeEndpoint)
} else {
$env:ANSYSLMD_LICENSE_FILE = '1055@localhost'
$journal = Join-Path $runDir 'license-check.jou'
@('/exit','yes') | Set-Content -LiteralPath $journal -Encoding ascii
$probeTimeoutSeconds = 120
$probeStarted = Get-Date
$outPath = Join-Path $runDir 'fluent-check.out'
$errPath = Join-Path $runDir 'fluent-check.err'
$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $FLUENT
$psi.Arguments = '3ddp -g -t1 -i "' + $journal + '"'
$psi.WorkingDirectory = $runDir
$psi.UseShellExecute = $false
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.CreateNoWindow = $true
$p = [System.Diagnostics.Process]::Start($psi)
Write-Output ("PROBE_PID=" + $p.Id)
$stdoutTask = $p.StandardOutput.ReadToEndAsync()
$stderrTask = $p.StandardError.ReadToEndAsync()
$exited = $p.WaitForExit($probeTimeoutSeconds * 1000)
if (-not $exited) {
  Write-Output ("PROBE_TIMEOUT_SECONDS=" + $probeTimeoutSeconds)
  & taskkill.exe /PID $p.Id /T /F | Out-Null
  $p.WaitForExit(15000) | Out-Null
  Write-Output 'PROBE_RESULT=UNKNOWN'
}
$stdout = if ($stdoutTask.Wait(15000)) { $stdoutTask.Result } else { '' }
$stderr = if ($stderrTask.Wait(15000)) { $stderrTask.Result } else { '' }
[System.IO.File]::WriteAllText($outPath, $stdout)
[System.IO.File]::WriteAllText($errPath, $stderr)
$exitCode = if ($p.HasExited) { $p.ExitCode } else { $null }
Write-Output ("PROBE_EXITCODE=" + $exitCode)
Write-Output ("STDOUT_BYTES=" + [Text.Encoding]::UTF8.GetByteCount($stdout) + " STDERR_BYTES=" + [Text.Encoding]::UTF8.GetByteCount($stderr))
Start-Sleep -Milliseconds 500
$transcripts = @(Get-ChildItem -LiteralPath $runDir -File -Filter 'fluent-*.trn' -ErrorAction SilentlyContinue | Where-Object { $_.LastWriteTime -ge $probeStarted } | Sort-Object LastWriteTime)
$trn = if ($transcripts.Count -gt 0) { $transcripts[$transcripts.Count - 1] } else { $null }
$trnComplete = $false
$solverPid = ''
if ($trn) {
  try {
    $trnText = Get-Content -LiteralPath $trn.FullName -Raw -ErrorAction Stop
    $trnComplete = [bool]($trnText -match 'Auto-Transcript Stop Time')
  } catch {}
  if ($trn.Name -match 'fluent-\d+-\d+-(\d+)\.trn') { $solverPid = $Matches[1] }
}
$logTail = @()
if ($LOG -and (Test-Path -LiteralPath $LOG)) { $logTail = @(Get-Content -LiteralPath $LOG -Tail 80 -ErrorAction SilentlyContinue) }
$logTail | Set-Content -LiteralPath (Join-Path $runDir 'license-log-post-probe.txt') -Encoding UTF8
$checkoutLines = @()
if ($solverPid) {
  $checkoutLines = @($logTail | Where-Object { $_ -match ('\[' + [regex]::Escape($solverPid) + '\]') -and $_ -match '\b(OUT|IN):' })
}
$outFeatures = @($checkoutLines | Where-Object { $_ -match 'OUT:' } | ForEach-Object { if ($_ -match 'OUT:\s*"([^"]+)"') { $Matches[1] } })
$inFeatures = @($checkoutLines | Where-Object { $_ -match 'IN:' } | ForEach-Object { if ($_ -match 'IN:\s*"([^"]+)"') { $Matches[1] } })
$remaining = @()
foreach ($rp in @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match '^(fluent|fl_mpi|cortex|flpm|ansysedt)' })) {
  $rpStart = $null
  try { $rpStart = $rp.StartTime } catch {}
  if ($rpStart -and $rpStart -ge $probeStarted) { $remaining += [pscustomobject]@{ ProcessName=$rp.ProcessName; Id=$rp.Id } }
}
$probePass = ($exitCode -eq 0) -and $exited -and ([Text.Encoding]::UTF8.GetByteCount($stderr) -eq 0) -and $trnComplete -and ($outFeatures -contains $FEATURE) -and ($inFeatures -contains $FEATURE) -and ($remaining.Count -eq 0)
$probeStatus = if ($probePass) { 'PROBE_PASS' } else { 'UNKNOWN' }
$transcriptPath = if ($trn) { $trn.FullName } else { $null }
$stdoutBytes = [Text.Encoding]::UTF8.GetByteCount($stdout)
$stderrBytes = [Text.Encoding]::UTF8.GetByteCount($stderr)
[pscustomobject]@{
  ProbeResult=$probeStatus; ProbePid=$p.Id; ExitCode=$exitCode; TimedOut=(-not $exited); TimeoutSeconds=$probeTimeoutSeconds
  StdoutBytes=$stdoutBytes; StderrBytes=$stderrBytes; Transcript=$transcriptPath; TranscriptComplete=$trnComplete
  SolverPid=$solverPid; FeaturesOut=$outFeatures; FeaturesIn=$inFeatures; RemainingFluentLikeProcesses=$remaining.Count
} | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $runDir 'probe-result.json') -Encoding UTF8
Write-Output ("PROBE_CHECKOUT_OUT=" + (($outFeatures | Select-Object -Unique) -join ','))
Write-Output ("PROBE_CHECKOUT_IN=" + (($inFeatures | Select-Object -Unique) -join ','))
Write-Output ("PROBE_TRANSCRIPT_COMPLETE=" + $trnComplete + " REMAINING=" + $remaining.Count)
}
```

Only the process tree rooted at `PROBE_PID` may be terminated on timeout. Preserve logs before any retry. PASS requires exit code 0, empty stderr, a complete transcript for this probe, target feature `OUT/IN`, target feature still available, and no process from the probe tree remaining.

## 6. Return

Return the parent contract fields: status, functional recovery, integrity/compliance, branch, diagnosis, endpoint/port validation, Host ID startup-enumeration evidence, `RootAmbiguous`/`RootSelection`, `ServiceAmbiguous`, `LogParseStatus`, probe facts, evidence directory and inventory summary. `PROBE_PASS` alone permits parent Preflight re-entry only within its gate; it does not load a case or authorize simulation. If `integrity_compliance` is `RISK`, report it separately and keep files unchanged.
