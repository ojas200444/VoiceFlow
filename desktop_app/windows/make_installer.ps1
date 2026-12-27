# Makes dist\VoiceFlow-Setup.exe:  make_installer.ps1 1.2.18
param([string]$Version)
$ErrorActionPreference = "Stop"

# Microsoft's own small installer for the component that shows VoiceFlow's window
New-Item -ItemType Directory -Force build | Out-Null
$wv = "build\MicrosoftEdgeWebview2Setup.exe"
Invoke-WebRequest "https://go.microsoft.com/fwlink/p/?LinkId=2124703" -OutFile $wv
$sig = Get-AuthenticodeSignature $wv
if ($sig.Status -ne "Valid" -or $sig.SignerCertificate.Subject -notmatch "O=Microsoft Corporation") { throw "WebView2 setup isn't signed by Microsoft" }

if (-not (Get-Command iscc -ErrorAction SilentlyContinue)) {
  if (-not (Test-Path "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe")) { choco install innosetup -y --no-progress }
}
$iscc = (Get-Command iscc -ErrorAction SilentlyContinue).Source
if (-not $iscc) { $iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" }
& $iscc "/DAppVersion=$Version" desktop_app\installer.iss
if ($LASTEXITCODE -ne 0) { throw "The installer couldn't be made" }
