# Windows Local FlexNet Recovery (Ansys 2024 R2 / v242)

Local endpoint is `1055@localhost`. `<Shared_Web_License_Server>` indicates the local vendor daemon is down; recover the local endpoint only and do not reconfigure remote license servers.

## 1. Dynamic Inventory (No Hardcoded Drives)

Write evidence to `$RecoveryDir` if provided, otherwise to `$env:OMP_FLUENT_WORKSPACE\license-recovery-<MMDD-HHmm>\` (falling back to `Join-Path $HOME "omp-fluent-workspace\license-recovery-<MMDD-HHmm>"`). Never print license keys or feature contents.

```powershell
if (-not $RecoveryDir) {
  $wsBase = if ($env:OMP_FLUENT_WORKSPACE) { $env:OMP_FLUENT_WORKSPACE } else { Join-Path $HOME 'omp-fluent-workspace' }
  $recoveryName = "license-recovery-$(Get-Date -Format 'MMdd-HHmm')"
  $RecoveryDir = Join-Path $wsBase $recoveryName
  if (Test-Path -LiteralPath $RecoveryDir) {
    $recoveryName = "license-recovery-$(Get-Date -Format 'MMdd-HHmmss')"
    $RecoveryDir = Join-Path $wsBase $recoveryName
  }
}
$runDir = [System.IO.Path]::GetFullPath($RecoveryDir)
New-Item -ItemType Directory -Path $runDir -Force | Out-Null

$candidates = @()
if ($env:AWP_ROOT242) { $candidates += $env:AWP_ROOT242.Trim('"') }
foreach ($pf in @($env:ProgramFiles, $env:ProgramW6432)) {
  if ($pf) { $candidates += (Join-Path $pf 'ANSYS Inc') }
}
foreach ($drive in [System.IO.DriveInfo]::GetDrives() | Where-Object { $_.DriveType -eq 'Fixed' -and $_.IsReady }) {
  $candidates += (Join-Path $drive.RootDirectory.FullName 'Program Files\ANSYS Inc')
}
$roots = foreach ($c in ($candidates | Where-Object { $_ } | Select-Object -Unique)) {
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
$env:ANSYSLMD_LICENSE_FILE = $PORT
$VENDOR = 'ansyslmd'
$FLUENT = Join-Path $Root 'v242\fluent\ntbin\win64\fluent.exe'
[pscustomobject]@{
  Root=$Root; Lmutil=$LMUTIL; Lic=$LIC; Log=$LOG; Service=$SERVICE
  Port=$PORT; Vendor=$VENDOR; Fluent=$FLUENT; Hostname=$env:COMPUTERNAME
  CapturedAt=(Get-Date -Format o)
} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runDir 'inventory.json') -Encoding UTF8
```

## 2. Status & Read-Only Integrity Baseline

```powershell
$stat = @(& $LMUTIL lmstat -a -c $PORT 2>&1)
$stat | Set-Content -LiteralPath (Join-Path $runDir 'lmstat.txt') -Encoding UTF8
Get-Service -Name $SERVICE | Select-Object Name,Status,StartType | ConvertTo-Json -Compress
Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match 'lmgrd|ansyslmd' } |
  Select-Object ProcessName,Id
if (Test-Path -LiteralPath $LOG) { Get-Content -LiteralPath $LOG -Tail 60 }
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
| --- | --- |
| `ONLINE` | Proceed to step 5 probe |
| `DAEMON_EXITED` | Run authorized `lmreread` once, then re-classify |
| `SERVICE_DOWN` | Obtain explicit authorization before starting/restarting service |
| `HOSTID_MISMATCH` | BLOCK; official entitlement reissue required |
| `UNKNOWN` | Preserve evidence; inspect `recurrence.md` |

## 4. Minimal Recovery

```powershell
& $LMUTIL lmreread -c $PORT -vendor $VENDOR
Start-Sleep -Seconds 3
& $LMUTIL lmstat -c $PORT -f $FEATURE
if (Test-Path -LiteralPath $LOG) { Get-Content -LiteralPath $LOG -Tail 20 }
```

## 5. Bounded 120 s Headless Fluent Probe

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

`PROBE_PASS` requires exit code 0, empty stderr, complete transcript, target feature `OUT/IN`, and no remaining child process from `PROBE_PID`.
