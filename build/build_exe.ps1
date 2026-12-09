param([string]$CertThumbprint = "", [switch]$SkipAudit)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
function Step($name, [scriptblock]$body) { Write-Host "`n== $name" -ForegroundColor Cyan; & $body; if ($LASTEXITCODE) { throw "$name failed ($LASTEXITCODE)" } }

$py = "$root\.venv-build\Scripts\python.exe"
Step "Clean virtual environment" {
    if (Test-Path .venv-build) { Remove-Item -Recurse -Force .venv-build }
    py -3 -m venv .venv-build
    & $py -m pip install --quiet --upgrade pip
    & $py -m pip install --quiet -r requirements.txt -r requirements-dev.txt
    & $py -m pip install --quiet --no-deps -e .
}
if (-not $SkipAudit) { Step "Dependency audit" { & $py -m pip_audit -r requirements.txt } }
Step "Tests" { & $py -m pytest -q }
Step "PyInstaller" {
    & $py -m PyInstaller --noconfirm --clean --onedir --windowed --name ForexApp `
        --workpath .pyi-build --distpath dist --specpath .pyi-build --paths src `
        --collect-submodules forex_app --collect-submodules keyring.backends `
        src\forex_app\__main__.py
    & $py -m PyInstaller --noconfirm --onedir --console --name ForexCLI `
        --workpath .pyi-build --distpath .pyi-build\cli --specpath .pyi-build --paths src `
        --collect-submodules forex_app --collect-submodules keyring.backends `
        src\forex_app\__main__.py
    Copy-Item .pyi-build\cli\ForexCLI\ForexCLI.exe dist\ForexApp\ -Force
}
$app = "$root\dist\ForexApp"
New-Item -ItemType Directory -Force "$app\config", "$app\sample_inputs" | Out-Null
Copy-Item config\settings.example.toml "$app\config\settings.toml" -Force
Copy-Item config\settings.example.toml, README.md, build\HOW_TO_USE.txt "$app" -Force
Copy-Item sample_inputs\*.csv "$app\sample_inputs" -Force
Step "Smoke test" { & "$app\ForexCLI.exe" demo --out "$root\.pyi-build\demo_check" }

$exe = "$app\ForexApp.exe"
if ($CertThumbprint) {
    $cert = Get-ChildItem Cert:\CurrentUser\My, Cert:\LocalMachine\My | Where-Object Thumbprint -eq $CertThumbprint | Select-Object -First 1
    if (-not $cert) { throw "Code-signing certificate $CertThumbprint not found" }
    $sig = Set-AuthenticodeSignature $exe -Certificate $cert -TimestampServer "http://timestamp.digicert.com" -HashAlgorithm SHA256
    if ($sig.Status -ne "Valid") { throw "Signing failed: $($sig.StatusMessage)" }
} else {
    Write-Warning "ForexApp.exe is NOT signed - do not distribute this build."
}
$version = (Select-String src\forex_app\__init__.py -Pattern '__version__ = "(.+)"').Matches[0].Groups[1].Value
$zip = "$root\dist\ForexApp_$version.zip"
Step "Zip" {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    Remove-Item $zip -ErrorAction SilentlyContinue
    [IO.Compression.ZipFile]::CreateFromDirectory($app, $zip, [IO.Compression.CompressionLevel]::Optimal, $true)
}
$iscc = Get-ChildItem "C:\Program Files*\Inno Setup*\ISCC.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
if ($iscc) {
    Step "Installer" { & $iscc.FullName /Q "/DAppVersion=$version" build\installer.iss }
    $setup = "$root\dist\ForexApp_Setup_$version.exe"
    if ($CertThumbprint) { Set-AuthenticodeSignature $setup -Certificate $cert -TimestampServer "http://timestamp.digicert.com" -HashAlgorithm SHA256 | Out-Null }
} else {
    Write-Warning "Inno Setup not found - no installer built (the zip can be shared instead)."
}
Write-Host "`nBuilt $exe"
foreach ($f in @($exe, $zip, $setup) | Where-Object { $_ -and (Test-Path $_) }) { Write-Host "$f`n  SHA-256: $((Get-FileHash $f -Algorithm SHA256).Hash)" }
