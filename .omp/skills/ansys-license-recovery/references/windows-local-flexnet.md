# Windows local FlexNet implementation

This workstation's license endpoint is `1055@localhost`. `<Shared_Web_License_Server>` means the local vendor daemon is down; recover that local endpoint. Do not connect to or repair a remote license server.

## 1. Inventory

Run from the project root. Evidence goes to `$RecoveryDir` when the parent supplied one, otherwise to `projects/$ProjectSlug/runs/<ProjectSlug>-license-<MMDD-HHmm>/`. Never write under the workspace `runs/` root. Do not print license keys or feature contents.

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
$candidates = @($env:AWP_ROOT242, $env:AWP_ROOT241,
                'C:\Program Files\ANSYS Inc', 'D:\Program Files\ANSYS Inc') |
              Where-Object { $_ } | Select-Object -Unique
$roots = foreach ($c in $candidates) {
  $p = if ($c -match '\\v\d{3}$') { Split-Path -Parent $c } else { $c }
  if (Test-Path -LiteralPath (Join-Path $p 'Shared Files')) { $p }
}
$Root = $roots | Select-Object -First 1
$LMUTIL = Get-ChildItem -LiteralPath (Join-Path $Root 'Shared Files') -Recurse -File `
            -Filter 'lmutil.exe' -ErrorAction SilentlyContinue |
          Select-Object -First 1 -ExpandProperty FullName
$LIC = Join-Path $Root 'Shared Files\Licensing\license_files\ansyslmd.lic'
$LOG = 'C:\ProgramData\AnsysLmd\license.log'
$SERVICE = (Get-Service | Where-Object { $_.DisplayName -match 'ANSYS.*License Manager' } |
            Select-Object -First 1).Name
$PORT = '1055@localhost'
$clientEndpoint = [string]$env:ANSYSLMD_LICENSE_FILE
$ignoredClientEndpoint = ''
if ($clientEndpoint -and $clientEndpoint -notmatch '(?i)@(localhost|127\.0\.0\.1)(:|$)') {
  $ignoredClientEndpoint = $clientEndpoint
}
$env:ANSYSLMD_LICENSE_FILE = $PORT
$VENDOR = 'ansyslmd'
$FLUENT = (Get-ChildItem -Path (Join-Path $Root 'v*\fluent\ntbin\win64\fluent.exe') |
           Select-Object -First 1).FullName
[pscustomobject]@{
  Root=$Root; Lmutil=$LMUTIL; Lic=$LIC; Log=$LOG; Service=$SERVICE
  Port=$PORT; Vendor=$VENDOR; Fluent=$FLUENT; Hostname=$env:COMPUTERNAME
  IgnoredClientEndpoint=$ignoredClientEndpoint
  CapturedAt=(Get-Date -Format o)
} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runDir 'inventory.json') -Encoding UTF8
```

Read the license file only far enough to verify `SERVER`, `VENDOR/DAEMON` and `USE_SERVER`; never persist keys. Re-discover `$LOG` from service/configuration when the conventional path is absent.

**Complete:** inventory paths exist, service/endpoint/vendor match configuration, and `inventory.json` contains no license content.

## 2. Status and integrity

```powershell
$stat = @(& $LMUTIL lmstat -a -c $PORT 2>&1)
$stat | Set-Content -LiteralPath (Join-Path $runDir 'lmstat.txt') -Encoding UTF8
Get-Service -Name $SERVICE | Select-Object Name,Status,StartType | ConvertTo-Json -Compress
Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match 'lmgrd|ansyslmd' } |
  Select-Object ProcessName,Id
Get-Content -LiteralPath $LOG -Tail 60
$h = ((& $LMUTIL lmhostid -ether 2>&1) -join "`n")
$hostid = if ($h -match '"([0-9a-fA-F]{12})"') { $Matches[1] } else { '' }
$serverLine = Get-Content -LiteralPath $LIC -TotalCount 20 |
  Where-Object { $_ -match '^\s*SERVER\s' } | Select-Object -First 1
$serverHostid = if ($serverLine -match '^\s*SERVER\s+\S+\s+([0-9a-fA-F]{12})') { $Matches[1] } else { '' }
$hostidMatch = ($hostid -ne '' -and $hostid -eq $serverHostid)
Write-Output ("HOSTID_LOCAL=$hostid SERVER=$serverHostid MATCH=$hostidMatch")
$vd = Get-ChildItem -LiteralPath (Join-Path $Root 'Shared Files\Licensing') -Recurse -File `
  -Filter 'ansyslmd.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
if ($vd) {
  [pscustomobject]@{Path=$vd.FullName; Signature=(Get-AuthenticodeSignature -LiteralPath $vd.FullName).Status.ToString()} |
    ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runDir 'integrity.json') -Encoding UTF8
}
$FEATURE = 'cfd_base'
```

Confirm the actual target feature from this product's `OUT/IN` log lines; the first alphabetic `cfd*` feature is not proof.

## 3. Classify

```powershell
$text = (@(Get-Content -LiteralPath (Join-Path $runDir 'lmstat.txt'))) -join "`n"
$lmgrdUp  = [bool]($text -match 'license server UP')
$daemonUp = [bool]($text -match 'ansyslmd:\s*UP')
$hostErr  = [bool]($text -match 'No valid hostids|Invalid host')
$netErr   = [bool]($text -match 'Network connect to THIS_HOST failed|\(-95,\d+\)')
$BRANCH = if (-not $hostidMatch) { 'HOSTID_MISMATCH' }
          elseif (-not $lmgrdUp) { 'SERVICE_DOWN' }
          elseif ($daemonUp) { 'ONLINE' }
          elseif ($hostErr -or $netErr) { 'DAEMON_EXITED' }
          else { 'UNKNOWN' }
Write-Output ("BRANCH=" + $BRANCH + " HOSTID_MATCH=" + $hostidMatch)
```

| Branch | Action |
|---|---|
| `ONLINE` | probe |
| `DAEMON_EXITED` | authorized reread, then classify once |
| `SERVICE_DOWN` | obtain authorization before service start; then classify once |
| host-id mismatch | BLOCK; entitlement must be reissued/corrected officially |
| `UNKNOWN` or integrity risk | preserve evidence; use recurrence guidance/site support |

## 4. Minimal recovery

```powershell
& $LMUTIL lmreread -c $PORT -vendor $VENDOR
Start-Sleep -Seconds 3
& $LMUTIL lmstat -c $PORT -f $FEATURE
Get-Content -LiteralPath $LOG -Tail 20
```

Run reread once. A hang or non-ONLINE result returns to status collection; do not loop. Service start/restart and prevention changes require explicit authorization and `recurrence.md`.

## 5. Bounded Fluent probe

```powershell
$env:ANSYSLMD_LICENSE_FILE = '1055@localhost'
@('/exit','yes') | Set-Content -LiteralPath (Join-Path $runDir 'license-check.jou') -Encoding ascii
$probeTimeoutSeconds = 120
$p = Start-Process -FilePath $FLUENT `
       -ArgumentList ('3ddp -g -t1 -i "' + (Join-Path $runDir 'license-check.jou') + '"') `
       -WorkingDirectory $runDir -WindowStyle Hidden -PassThru `
       -RedirectStandardOutput (Join-Path $runDir 'fluent-check.out') `
       -RedirectStandardError  (Join-Path $runDir 'fluent-check.err')
Write-Output ("PROBE_PID=" + $p.Id)
$exited = $p.WaitForExit($probeTimeoutSeconds * 1000)
if (-not $exited) {
  Write-Output ("PROBE_TIMEOUT_SECONDS=" + $probeTimeoutSeconds)
  & taskkill.exe /PID $p.Id /T /F | Out-Null
  $p.WaitForExit(15000) | Out-Null
  Write-Output 'PROBE_RESULT=UNKNOWN'
  exit 124
}
$p.WaitForExit()
Write-Output ("PROBE_EXITCODE=" + $p.ExitCode)
```

Only the process tree rooted at `PROBE_PID` may be terminated on timeout. Preserve logs before any retry. PASS requires exit code 0, empty error output, a complete transcript, target feature `OUT/IN`, target feature still available, and no process from the probe tree remaining.

## 6. Return

Return the parent contract fields: status, functional recovery, integrity/compliance, branch, evidence directory and probe facts. `PROBE_PASS` alone permits parent Preflight re-entry; it does not load a case or authorize simulation.