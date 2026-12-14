$ErrorActionPreference = 'Continue'
$ProjectSlug = 'absorber-chimney-precheck'
$stamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ')
$RecoveryDir = Join-Path (Get-Location) ("projects\$ProjectSlug\runs\license-recovery-$stamp")
$runDir = [System.IO.Path]::GetFullPath($RecoveryDir)
$rootRuns = [System.IO.Path]::GetFullPath((Join-Path (Get-Location) 'runs'))
$underRootRuns = $runDir.Equals($rootRuns, [StringComparison]::OrdinalIgnoreCase) -or $runDir.StartsWith($rootRuns + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)
if ($underRootRuns) { throw "Refusing license evidence under the workspace runs/ root: $runDir" }
New-Item -ItemType Directory -Path $runDir -Force | Out-Null
Write-Output ("EVIDENCE_DIR=" + $runDir)

$candidates = @($env:AWP_ROOT242, $env:AWP_ROOT241, 'C:\Program Files\ANSYS Inc', 'D:\Program Files\ANSYS Inc') | Where-Object { $_ } | Select-Object -Unique
$roots = foreach ($c in $candidates) { $p = if ($c -match '\\v\d{3}$') { Split-Path -Parent $c } else { $c }; if (Test-Path -LiteralPath (Join-Path $p 'Shared Files')) { $p } }
$Root = $roots | Select-Object -First 1
$LMUTIL = Get-ChildItem -LiteralPath (Join-Path $Root 'Shared Files') -Recurse -File -Filter 'lmutil.exe' -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName
$LIC = Join-Path $Root 'Shared Files\Licensing\license_files\ansyslmd.lic'
$LOG = 'C:\ProgramData\AnsysLmd\license.log'
$SERVICE = (Get-Service | Where-Object { $_.DisplayName -match 'ANSYS.*License Manager' } | Select-Object -First 1).Name
$PORT = '1055@localhost'
$clientEndpoint = [string]$env:ANSYSLMD_LICENSE_FILE
$ignored = ''
if ($clientEndpoint -and $clientEndpoint -notmatch '(?i)@(localhost|127\.0\.0\.1)(:|$)') { $ignored = $clientEndpoint }
$env:ANSYSLMD_LICENSE_FILE = $PORT
$VENDOR = 'ansyslmd'
$FLUENT = (Get-ChildItem -Path (Join-Path $Root 'v*\fluent\ntbin\win64\fluent.exe') | Select-Object -First 1).FullName
$FEATURE = 'cfd_base'
Write-Output ("ROOT=$Root")
Write-Output ("LMUTIL=$LMUTIL")
Write-Output ("SERVICE=$SERVICE FLUENT=$FLUENT IGNORED_ENDPOINT=$ignored")

$svc = Get-Service -Name $SERVICE -ErrorAction SilentlyContinue
Write-Output ("SERVICE_STATE=" + $svc.Status)

$stat = @(& $LMUTIL lmstat -a -c $PORT 2>&1)
$stat | Set-Content -LiteralPath (Join-Path $runDir 'lmstat.txt') -Encoding UTF8
Write-Output ("LMSTAT_LINES=" + $stat.Count)

$h = ((& $LMUTIL lmhostid -ether 2>&1) -join "`n")
$hostid = if ($h -match '"([0-9a-fA-F]{12})"') { $Matches[1] } else { '' }
$serverLine = Get-Content -LiteralPath $LIC -TotalCount 20 | Where-Object { $_ -match '^\s*SERVER\s' } | Select-Object -First 1
$serverHostid = if ($serverLine -match '^\s*SERVER\s+\S+\s+([0-9a-fA-F]{12})') { $Matches[1] } else { '' }
$hostidMatch = ($hostid -ne '' -and $hostid -eq $serverHostid)
Write-Output ("HOSTID_LOCAL=$hostid SERVER=$serverHostid MATCH=$hostidMatch")

function Get-Class([string[]]$lines) {
  $text = ($lines) -join "`n"
  $lmgrdUp  = [bool]($text -match 'license server UP')
  $daemonUp = [bool]($text -match 'ansyslmd:\s*UP')
  $hostErr  = [bool]($text -match 'No valid hostids|Invalid host')
  $netErr   = [bool]($text -match 'Network connect to THIS_HOST failed|\(-95,\d+\)')
  $daemonGone = [bool]($text -match 'ansyslmd:.*(exited|ERROR|Cannot|down)')
  if (-not $lmgrdUp) { return 'SERVICE_DOWN' }
  if ($daemonUp) { return 'ONLINE' }
  if ($hostErr -or $netErr -or $daemonGone) { return 'DAEMON_EXITED' }
  return 'UNKNOWN'
}
$BRANCH = Get-Class $stat
Write-Output ("BRANCH1=" + $BRANCH + " HOSTID_MATCH=" + $hostidMatch)

if ($BRANCH -eq 'DAEMON_EXITED') {
  & $LMUTIL lmreread -c $PORT -vendor $VENDOR 2>&1 | Set-Content (Join-Path $runDir 'lmreread.txt') -Encoding UTF8
  Start-Sleep -Seconds 5
  $stat2 = @(& $LMUTIL lmstat -a -c $PORT 2>&1)
  $stat2 | Set-Content -LiteralPath (Join-Path $runDir 'lmstat-after.txt') -Encoding UTF8
  $BRANCH = Get-Class $stat2
  Write-Output ("BRANCH2=" + $BRANCH)
}

$f = @(& $LMUTIL lmstat -c $PORT -f $FEATURE 2>&1)
$f | Set-Content (Join-Path $runDir 'feature-cfd_base.txt') -Encoding UTF8
$ftext = ($f) -join "`n"
Write-Output ("FEATURE_PRESENT=" + [bool]($ftext -match $FEATURE))

if ($BRANCH -eq 'ONLINE') {
  $env:ANSYSLMD_LICENSE_FILE = '1055@localhost'
  @('/exit','yes') | Set-Content -LiteralPath (Join-Path $runDir 'license-check.jou') -Encoding ascii
  $probeTimeoutSeconds = 120
  $p = Start-Process -FilePath $FLUENT -ArgumentList ('3ddp -g -t1 -i "' + (Join-Path $runDir 'license-check.jou') + '"') -WorkingDirectory $runDir -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $runDir 'fluent-check.out') -RedirectStandardError (Join-Path $runDir 'fluent-check.err')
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
  $errTxt = (Get-Content -LiteralPath (Join-Path $runDir 'fluent-check.err') -ErrorAction SilentlyContinue) -join ''
  $outTxt = (Get-Content -LiteralPath (Join-Path $runDir 'fluent-check.out') -ErrorAction SilentlyContinue) -join "`n"
  $errEmpty = [string]::IsNullOrEmpty($errTxt.Trim())
  $featOutIn = [bool]($outTxt -match 'cfd_base' -and $outTxt -match '(\bOUT\b|\bIN\b)')
  Write-Output ("PROBE_ERR_EMPTY=" + $errEmpty + " FEATURE_OUTIN=" + $featOutIn)
  if ($p.ExitCode -eq 0 -and $errEmpty) { Write-Output 'PROBE_PASS' } else { Write-Output 'PROBE_FAIL' }
} else {
  Write-Output ("PROBE_SKIPPED BRANCH=" + $BRANCH)
}

if (Test-Path $LOG) { Get-Content $LOG -Tail 120 | Set-Content (Join-Path $runDir 'license-log-tail.txt') -Encoding UTF8 }
