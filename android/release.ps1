# Builds the Android app and puts it into web\app\, from where the next deploy.ps1 takes it to the server: the app then
# offers the update in its Settings, and a phone's browser the app itself.
#   powershell -File android\release.ps1
# Needs a JDK 17+ and the Android SDK (local.properties: sdk.dir=..., and catfin.server=https://your-server:8446 if the
# app should know its address; without it, it asks). The build number is the minutes since 2025, so it only goes up.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$web = Join-Path (Split-Path -Parent $here) 'web\app'

$build = [int][math]::Floor(((Get-Date).ToUniversalTime() - [datetime]'2025-01-01').TotalMinutes)
$out = Join-Path $here 'app\build'
$cache = Join-Path $here '.gradle'
$line = Get-Content (Join-Path $here 'local.properties') -ErrorAction SilentlyContinue | Where-Object { $_ -match '^catfin\.build=(.+)$' }
if ($line) { $folder = ($line -replace '^catfin\.build=', '').Trim(); $out = Join-Path $folder 'app'; $cache = Join-Path $folder 'gradle-project' }

Push-Location $here
try {
  & .\gradlew.bat --project-cache-dir $cache "-PcatfinBuild=$build" ':app:testDebugUnitTest' ':app:assembleRelease' --console=plain -q
  if ($LASTEXITCODE -ne 0) { throw 'the build failed' }
} finally { Pop-Location }

New-Item -ItemType Directory -Force $web | Out-Null
Copy-Item (Join-Path $out 'outputs\apk\release\app-release.apk') (Join-Path $web 'catfin.apk') -Force
Set-Content -Path (Join-Path $web 'version') -Value $build -NoNewline -Encoding ascii
Write-Host ("build {0}, {1:N1} MB, in {2}" -f $build, ((Get-Item (Join-Path $web 'catfin.apk')).Length / 1MB), $web)
