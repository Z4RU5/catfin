# Deploys Catfin from a Windows PC to the server: runs the tests, copies server\, web\, system\ and a VERSION stamp to
# ~/catfin-setup on the server, then runs system/setup.sh there with sudo. Safe to run again after a change.
#   powershell -File deploy.ps1 [-Target user@host] [-Owner you@example.com] [-DryRun] [-SkipTests]
# The server is -Target, or the first line of deploy.target next to this script (kept out of git: it is your address).
# -Owner (your Tailscale login) is only needed on the first run, when the server has no config yet.
# Windows' own OpenSSH is used by full path.
param([string]$Target = '', [string]$Owner = '', [switch]$DryRun, [switch]$SkipTests)
$ErrorActionPreference = 'Stop'

$ssh = 'C:\Windows\System32\OpenSSH\ssh.exe'
$scp = 'C:\Windows\System32\OpenSSH\scp.exe'
$remote = 'catfin-setup'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

if (-not $Target) {
  $file = Join-Path $here 'deploy.target'
  if (Test-Path $file) { $Target = (Get-Content $file -TotalCount 1).Trim() }
}
if ($Target -notmatch '^[A-Za-z0-9._-]+@[A-Za-z0-9.:_-]+$') { throw 'where to? -Target user@host, or put user@host in deploy.target' }
if ($Owner -and $Owner -notmatch '^[A-Za-z0-9._%+@-]+$') { throw "that does not look like a Tailscale login: $Owner" }

if (-not $SkipTests) {
  Write-Host '-- tests'
  Push-Location $here
  try { python -m unittest discover -s tests; if ($LASTEXITCODE -ne 0) { throw 'the tests failed: nothing was deployed' } }
  finally { Pop-Location }
}

$stamp = Get-Date -Format 'yyyy-MM-dd HH:mm'
$version = Join-Path $env:TEMP 'catfin-VERSION'
Set-Content -Path $version -Value $stamp -NoNewline -Encoding ascii
$setup = "sudo bash ~/$remote/system/setup.sh" + $(if ($Owner) { " '$Owner'" } else { '' })

$steps = @(
  @{ what = "fresh ~/$remote on the server"; exe = $ssh; args = @('-o', 'BatchMode=yes', $Target, "chmod -R u+w ~/$remote 2>/dev/null; rm -rf ~/$remote && mkdir -p ~/$remote") },
  @{ what = 'copy the files'; exe = $scp; args = @('-o', 'BatchMode=yes', '-r', (Join-Path $here 'server'), (Join-Path $here 'web'), (Join-Path $here 'system'), "${Target}:$remote/") },
  @{ what = 'copy the version'; exe = $scp; args = @('-o', 'BatchMode=yes', $version, "${Target}:$remote/VERSION") },
  @{ what = 'run setup.sh'; exe = $ssh; args = @('-o', 'BatchMode=yes', $Target, "find ~/$remote -name __pycache__ -prune -exec rm -rf {} + ; $setup") }
)
foreach ($s in $steps) {
  Write-Host "-- $($s.what)"
  if ($DryRun) { Write-Host "   $($s.exe) $($s.args -join ' ')"; continue }
  & $s.exe @($s.args)
  if ($LASTEXITCODE -ne 0) { throw "$($s.what) failed (exit $LASTEXITCODE)" }
}
Write-Host "deployed $stamp"
