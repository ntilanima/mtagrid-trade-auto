#Requires -RunAsAdministrator
<#
.SYNOPSIS
  Convenience wrapper for deploy/cloud-bridge/README.md on a Windows VM.

.DESCRIPTION
  The authoritative steps are the README; this script only automates the Windows
  plumbing (venv, secret-file ACL, firewall rule, scheduled task).

  It deliberately does **not** decide the shared secret, the bind address or the
  live switch. That is `python -m bridge.mt5_bridge.provision`, which is unit
  tested on Linux because those are the decisions an installer must not get
  wrong. `-AllowLive` without `-ConfirmLive` is passed through and refused there.

  Safe to re-run: the token is reused unless you rotate it, and every step checks
  for existing state first. Run with -WhatIf to see the plan.

.PARAMETER RepoPath
  Where the repository lives (or will be cloned).

.PARAMETER RepoUrl
  Git URL to clone when RepoPath has no checkout.

.PARAMETER ClientIp
  The Ubuntu host's public IP. The bridge port is opened to this address only.
  Omitting it skips the firewall rule (the tunnel/TLS-proxy case).

.EXAMPLE
  .\provision.ps1 -RepoUrl https://github.com/ntilanima/mtagrid-trade-auto.git `
      -ClientIp 203.0.113.10 -BehindTlsProxy `
      -AllowedServers "EGM Securities-Demo,EGM Securities" -RegisterTask
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
  [string]$RepoPath = "C:\mt5-bridge",
  [string]$RepoUrl = "",
  [string]$ServiceUser = "mt5svc",
  [string]$ClientIp = "",
  [int]$Port = 8765,
  [string]$Symbols = "EURUSD,GBPUSD,USDJPY,USDCHF,AUDUSD,USDCAD,NZDUSD",
  [string]$AllowedServers = "",
  [string]$TerminalPath = "",
  [string]$TerminalRoot = "",
  [switch]$BehindTlsProxy,
  [switch]$AllowLive,
  [switch]$ConfirmLive,
  [switch]$SkipFirewall,
  [switch]$RegisterTask
)

$ErrorActionPreference = "Stop"
function Step($message) { Write-Host "==> $message" -ForegroundColor Cyan }
function Fail($message) { throw $message }

# --- 0. prerequisites -------------------------------------------------------
Step "Checking Git and Python 3.12"
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
  Fail "git is not installed. Install it (winget install Git.Git) and re-run."
}
$python = Join-Path $RepoPath ".venv-bridge\Scripts\python.exe"
if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
  Step "Python launcher missing; installing Python 3.12"
  winget install --id Python.Python.3.12 -e --accept-source-agreements --accept-package-agreements
  if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    Fail "Python 3.12 is still unavailable. Install it manually, then re-run."
  }
}

# --- 1. checkout ------------------------------------------------------------
if (Test-Path (Join-Path $RepoPath "bridge\mt5_bridge\provision.py")) {
  Step "Repository present; fast-forwarding"
  if ($PSCmdlet.ShouldProcess($RepoPath, "git pull --ff-only")) {
    git -C $RepoPath pull --ff-only
    if ($LASTEXITCODE -ne 0) { Fail "git pull failed; resolve it before provisioning." }
  }
} else {
  if (-not $RepoUrl) {
    Fail "No checkout at $RepoPath and no -RepoUrl. Clone it first or pass -RepoUrl."
  }
  Step "Cloning $RepoUrl into $RepoPath"
  if ($PSCmdlet.ShouldProcess($RepoPath, "git clone")) {
    git clone $RepoUrl $RepoPath
    if ($LASTEXITCODE -ne 0) { Fail "git clone failed." }
  }
}

# --- 2. virtual environment -------------------------------------------------
if (-not (Test-Path $python)) {
  Step "Creating the bridge virtual environment"
  if ($PSCmdlet.ShouldProcess($RepoPath, "py -3.12 -m venv .venv-bridge")) {
    Push-Location $RepoPath
    try { py -3.12 -m venv .venv-bridge } finally { Pop-Location }
  }
}
Step "Installing bridge requirements"
if ($PSCmdlet.ShouldProcess($python, "pip install -r bridge\requirements.txt")) {
  & $python -m pip install --disable-pip-version-check -r (Join-Path $RepoPath "bridge\requirements.txt")
  if ($LASTEXITCODE -ne 0) { Fail "pip install failed." }
}

# --- 3. configuration (delegated) ------------------------------------------
$provisionArgs = @(
  "-m", "bridge.mt5_bridge.provision",
  "--apply", "--print-token",
  "--port", "$Port",
  "--symbols", $Symbols
)
if ($AllowedServers) { $provisionArgs += @("--allowed-servers", $AllowedServers) }
if ($TerminalPath)   { $provisionArgs += @("--terminal-path", $TerminalPath) }
if ($TerminalRoot)   { $provisionArgs += @("--terminal-root", $TerminalRoot) }
if ($BehindTlsProxy) {
  $provisionArgs += @("--host", "127.0.0.1", "--behind-tls-proxy")
} else {
  $provisionArgs += @("--host", "0.0.0.0")
}
if ($AllowLive)   { $provisionArgs += "--allow-live" }
if ($ConfirmLive) { $provisionArgs += "--confirm-live" }

Step "Rendering bridge\.env.bridge (the token is printed once, below)"
if ($PSCmdlet.ShouldProcess((Join-Path $RepoPath "bridge\.env.bridge"), "provision --apply")) {
  Push-Location $RepoPath
  try { & $python @provisionArgs } finally { Pop-Location }
  if ($LASTEXITCODE -ne 0) {
    Fail "Provisioning refused (exit $LASTEXITCODE). Read the message above; nothing was written."
  }
}

# --- 4. secret-file ACL -----------------------------------------------------
$envFile = Join-Path $RepoPath "bridge\.env.bridge"
if (Test-Path $envFile) {
  Step "Restricting $envFile to $ServiceUser"
  if ($PSCmdlet.ShouldProcess($envFile, "icacls")) {
    icacls $envFile /inheritance:r /grant:r "${ServiceUser}:(R)" "Administrators:(F)" | Out-Null
    if ($LASTEXITCODE -ne 0) {
      Write-Warning "icacls failed; restrict the file manually (README §4)."
    }
  }
}

# --- 5. firewall ------------------------------------------------------------
if (-not $SkipFirewall) {
  if (-not $ClientIp) {
    Write-Warning "No -ClientIp: no firewall rule was created. The bridge port must not be reachable from the internet; use a tunnel or pass the Ubuntu host's IP."
  } else {
    $ruleName = "MT5 Bridge $Port"
    if (-not (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)) {
      Step "Allowing TCP $Port from $ClientIp only"
      if ($PSCmdlet.ShouldProcess($ruleName, "New-NetFirewallRule")) {
        New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Action Allow `
          -Protocol TCP -LocalPort $Port -RemoteAddress $ClientIp | Out-Null
      }
    } else {
      Step "Firewall rule '$ruleName' already exists"
    }
  }
}

# --- 6. scheduled task ------------------------------------------------------
if ($RegisterTask) {
  $taskName = "MT5 Bridge"
  Step "Registering '$taskName' at logon for $ServiceUser"
  if ($PSCmdlet.ShouldProcess($taskName, "schtasks /create")) {
    $command = "`"$python`" -m bridge.mt5_bridge"
    schtasks /create /f /tn $taskName /sc onlogon /ru $ServiceUser /rl highest /tr $command
    if ($LASTEXITCODE -ne 0) {
      Write-Warning "Task registration failed. Run the command in README §5 manually."
    } elseif ($PSCmdlet.ShouldProcess($taskName, "schtasks /run")) {
      schtasks /run /tn $taskName
    }
  }
}

# --- 7. prove it answers ----------------------------------------------------
Step "Local liveness check"
Start-Sleep -Seconds 3
try {
  $live = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/livez" -TimeoutSec 10
  Write-Host ("livez: {0} {1}" -f $live.service, $live.version) -ForegroundColor Green
} catch {
  Write-Warning "No answer on 127.0.0.1:$Port/livez yet. Start the task/terminal, then check again (README §5)."
}

Write-Host ""
Write-Host "Next:" -ForegroundColor Cyan
Write-Host "  1. start the terminal once in $ServiceUser's session (README §2)"
Write-Host "  2. copy the Ubuntu-side lines printed above into the app's .env"
Write-Host "  3. on the Ubuntu host: python scripts/verify_mt5_gateway.py --expect-tls --require-terminal"
