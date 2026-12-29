param(
    [Parameter(Mandatory=$true)][string]$Work,
    [Parameter(Mandatory=$true)][string]$OutputDir,
    [string]$Python="python",
    [string]$MakeNSIS="makensis.exe",
    [switch]$SkipFreeze
)
$ErrorActionPreference="Stop"
Set-Location $PSScriptRoot\..
$Work = [IO.Path]::GetFullPath($Work)
$OutputDir = [IO.Path]::GetFullPath($OutputDir)
New-Item -ItemType Directory -Force $Work,$OutputDir | Out-Null
$env:PYINSTALLER_CONFIG_DIR = "$Work\pyinstaller"
$env:PYTHONUTF8 = "1"
$nsis = (Get-Command $MakeNSIS).Source
$hashes = @{
    "bin\quarkdrive-webdav.exe"="071BA31E28AA8B75D26C4570DB278E28041C6DED7B5CE7E25C3ACD3F13AA80B1"
    "bin\rclone.exe"="A85E45EA173C71FBA29698C784A2AF6173A3BAAFC522E67B409C3DE6C4AD80C7"
    "$Work\winfsp-2.2.26323.msi"="36ce01f9eedbbe6842b7fb4bedc79d7d4f71983e8aceb6877b46a07b331c7e19"
}
foreach ($file in $hashes.Keys) {
    if ((Get-FileHash -LiteralPath $file).Hash -ne $hashes[$file]) {throw "Unexpected binary $file"}
}
$dist = "$Work\dist\QuarkDrive"
if (!$SkipFreeze) {
    & $Python -m PyInstaller --noconfirm --windowed --onedir --noupx --name QuarkDrive --icon "$pwd\frontend\app.ico" --distpath "$Work\dist" --workpath "$Work\build" --specpath "$Work" --add-data "$pwd\frontend;frontend" --add-data "$pwd\notices;notices" --add-binary "$pwd\bin\rclone.exe;bin" --add-binary "$pwd\bin\quarkdrive-webdav.exe;bin" --collect-submodules uvicorn --hidden-import win32timezone run.py
    if ($LASTEXITCODE) {throw "PyInstaller failed"}
    & $Python packaging/licenses.py "$dist\_internal\notices"
    if ($LASTEXITCODE) {throw "License collection failed"}
}
$remove = foreach ($item in Get-ChildItem -LiteralPath $dist -File -Recurse) {
    'Delete "$INSTDIR\' + $item.FullName.Substring($dist.Length+1) + '"'
}
$remove += foreach ($item in (Get-ChildItem -LiteralPath $dist -Directory -Recurse | Sort-Object FullName -Descending)) {
    'RMDir "$INSTDIR\' + $item.FullName.Substring($dist.Length+1) + '"'
}
[IO.File]::WriteAllLines("$Work\uninstall.nsh", [string[]]$remove, (New-Object System.Text.UTF8Encoding $true))
& $nsis /V3 "/DWORK=$Work" "/DOUTPUT=$OutputDir" packaging\setup.nsi
if ($LASTEXITCODE) {throw "Installer compilation failed"}
$installer = Get-Item "$OutputDir\QuarkDrive-WebDAV-1.0.2-x64-Setup.exe"
((Get-FileHash $installer).Hash.ToLower() + '  ' + $installer.Name) | Set-Content -Encoding ascii "$OutputDir\SHA256SUMS.txt"
