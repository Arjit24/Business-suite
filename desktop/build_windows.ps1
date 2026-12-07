# Builds the Windows installer on a Windows computer, without GitHub Actions.
# It does what the Windows job in .github/workflows/desktop.yml does.
#
# From the source folder, in PowerShell:
#
#   powershell -ExecutionPolicy Bypass -File desktop\build_windows.ps1
#
# It installs Python 3.12 and Inno Setup 6 with winget if they're missing.
# Then it packages the app with PyInstaller and starts the packaged app to
# check it serves pages and hands over to a second copy. Last, it writes
# dist\Orvel-Setup-<version>-windows.exe and
# dist\Orvel-<version>-windows-portable.zip.

$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)

function Step($text) { Write-Host "`n== $text" -ForegroundColor Cyan }

function Find-Python {
    try { $exe = & py -3.12 -c 'import sys; print(sys.executable)' 2>$null } catch { $exe = $null }
    if ($LASTEXITCODE -eq 0 -and $exe) { return $exe.Trim() }
    return $null
}

function Find-Iscc {
    foreach ($path in @(
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
    )) { if (Test-Path $path) { return $path } }
    return $null
}

Step 'Python 3.12'
$python = Find-Python
if (-not $python) {
    winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
    $python = Find-Python
    if (-not $python) { throw 'Python 3.12 was installed but not found: open a new PowerShell window and run this again.' }
}
Write-Host $python

Step 'Inno Setup 6'
$iscc = Find-Iscc
if (-not $iscc) {
    winget install -e --id JRSoftware.InnoSetup --accept-package-agreements --accept-source-agreements
    $iscc = Find-Iscc
    if (-not $iscc) { throw 'Inno Setup was installed but ISCC.exe was not found.' }
}
Write-Host $iscc

Step 'Install'
if (Test-Path .venv-windows) { Remove-Item -Recurse -Force .venv-windows }
& $python -m venv .venv-windows
$py = Resolve-Path .venv-windows\Scripts\python.exe
& $py -m pip install --quiet --upgrade pip
& $py -m pip install --quiet -r requirements/desktop.txt pytest pytest-django
if ($LASTEXITCODE -ne 0) { throw 'pip install failed.' }
$version = (& $py -c 'import suite; print(suite.__version__)').Trim()
Write-Host "Orvel $version"

Step 'Desktop tests'
& $py -m pytest desktop -q -p no:cacheprovider
if ($LASTEXITCODE -ne 0) { throw 'Desktop tests failed.' }

Step 'Package with PyInstaller'
if (Test-Path dist) { Remove-Item -Recurse -Force dist }
if (Test-Path build) { Remove-Item -Recurse -Force build }
& $py -m PyInstaller desktop/business_suite.spec --noconfirm --log-level WARN
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }

Step 'Start the packaged app'
$env:SUITE_DATA_DIR = Join-Path $env:TEMP "orvel-build-check-$(Get-Random)"
$exe = 'dist\Orvel\Orvel.exe'
$app = Start-Process -FilePath $exe -ArgumentList '--no-window', '--port', '8765' -PassThru
$ok = $false
foreach ($attempt in 1..90) {
    Start-Sleep -Seconds 1
    if ($app.HasExited) { break }
    try {
        $page = Invoke-WebRequest -Uri 'http://127.0.0.1:8765/setup/' -UseBasicParsing -TimeoutSec 5
        if ($page.StatusCode -eq 200) { $ok = $true; break }
    } catch { }
}
try {
    if ($ok) {
        $css = Invoke-WebRequest -Uri 'http://127.0.0.1:8765/static/suite/suite.css' -UseBasicParsing
        if ($css.StatusCode -ne 200) { throw 'The stylesheet was not served.' }
        $second = Start-Process -FilePath $exe -ArgumentList '--no-window' -PassThru
        if (-not $second.WaitForExit(60000)) { Stop-Process -Id $second.Id -Force; throw 'A second copy kept running.' }
        if ($second.ExitCode -ne 0) { throw "The second copy exited with code $($second.ExitCode)." }
        if ($app.HasExited) { throw 'The first copy stopped when the second one started.' }
    }
} finally {
    if (-not $app.HasExited) { Stop-Process -Id $app.Id -Force }
    if (Test-Path "$env:SUITE_DATA_DIR\app.log") { Get-Content "$env:SUITE_DATA_DIR\app.log" -Tail 40 }
    Remove-Item Env:SUITE_DATA_DIR
}
if (-not $ok) { throw 'The packaged app did not serve the setup page within 90 seconds.' }

Step 'Wrap (installer and .zip)'
& $iscc "/DAppVersion=$version" desktop\installer.iss
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed with exit code $LASTEXITCODE" }
Compress-Archive -Path 'dist\Orvel' -DestinationPath "dist\Orvel-$version-windows-portable.zip" -Force

Step 'Done'
Get-ChildItem dist -File | Format-Table Name, @{ n = 'MB'; e = { [math]::Round($_.Length / 1MB, 1) } }
Write-Host 'Send these two files back: the Setup .exe and the portable .zip.'
