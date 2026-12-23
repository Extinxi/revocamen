# Installs Revocamen, tries it and removes it again. Only for a throwaway Windows, such as
# GitHub's: it changes the Claude Code settings and the vault of the user who runs it.
$ErrorActionPreference = 'Stop'
if (-not $env:GITHUB_ACTIONS) { throw 'Run this only on a throwaway Windows.' }

function Check($what, $good) {
    if (-not $good) { throw "FAILED: $what" }
    Write-Host "OK: $what"
}
function Run($program, $arguments) {
    $process = Start-Process $program $arguments -PassThru
    if (-not $process.WaitForExit(180000)) { $process.Kill(); throw "$program took too long" }
    return $process.ExitCode
}

$setup = (Get-ChildItem dist\*-setup.exe).FullName
$app = "$env:LOCALAPPDATA\Programs\Revocamen"
$settings = "$env:USERPROFILE\.claude\settings.json"
$vault = 'C:\ProgramData\Revocamen'
$run = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$quiet = '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART'

function StartHidden {
    $process = Start-Process "$app\Revocamen.exe" '--background' -PassThru
    Start-Sleep 10
    Check 'it runs in the background' (-not $process.HasExited)
    return $process
}

Check 'installs' ((Run $setup "$quiet /CURRENTUSER") -eq 0)
$running = StartHidden
Check 'installs over a running one' ((Run $setup "$quiet /CURRENTUSER") -eq 0)
Check 'that one was asked to end' $running.HasExited
Check 'the programs are there' ((Test-Path "$app\Revocamen.exe") -and (Test-Path "$app\revocamen-hook.exe"))
Check 'the licenses are there' ((Select-String -Quiet 'OpenSSL' "$app\_internal\licenses.txt") -and -not (Test-Path "$app\_internal\setuptools"))
Check 'it has a place in the Start menu' (Test-Path "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Revocamen.lnk")

$code = Run "$app\Revocamen.exe" "--self-test $env:RUNNER_TEMP\report.txt"
Get-Content "$env:RUNNER_TEMP\report.txt"
Check 'the self-test passes' ($code -eq 0)

# As a person would leave it: Claude Code connected, and copies in the vault.
New-Item -ItemType Directory -Force (Split-Path $settings) | Out-Null
[IO.File]::WriteAllText($settings, "{`n  `"theme`": `"dark`"`n}`n")
$before = Get-FileHash $settings
$env:PYTHONPATH = 'src'
python -c @'
import os
from pathlib import Path
from revocamen.claude_code import add_hooks
from revocamen.tasks import Tasks
from revocamen.vault import Vault
app = Path(os.environ['LOCALAPPDATA'], 'Programs', 'Revocamen', 'revocamen-hook.exe')
add_hooks(Path.home() / '.claude' / 'settings.json', [str(app), 'revocamen.hook', r'C:\ProgramData\Revocamen'])
folder = Path(os.environ['RUNNER_TEMP'], 'mine')
folder.mkdir()
(folder / 'a.txt').write_text('mine')
Tasks(Vault(Path(r'C:\ProgramData\Revocamen'))).protect(folder)
'@
if (-not (Test-Path $run)) { New-Item $run -Force | Out-Null }
New-ItemProperty $run -Name Revocamen -Value "`"$app\Revocamen.exe`" --background" -Force | Out-Null
Check 'Claude Code is connected' ((Get-Content $settings -Raw) -match 'revocamen-hook')

$running = StartHidden
Check 'uninstalls' ((Run "$app\unins000.exe" $quiet) -eq 0)
# The uninstaller goes on for a moment in a copy of itself.
for ($i = 0; $i -lt 60 -and (Test-Path "$app\Revocamen.exe"); $i++) { Start-Sleep 1 }
Check 'the running one was asked to end' $running.HasExited
Check 'it no longer starts with Windows' (-not (Get-ItemProperty $run).PSObject.Properties['Revocamen'])
Check 'the programs are gone' (-not (Test-Path "$app\Revocamen.exe"))
Check 'the settings are what they were' ((Get-FileHash $settings).Hash -eq $before.Hash)
Check 'nobody was asked, so the copies are still there' (Test-Path "$vault\vault.db")
Check "the person's own file is still there" (Test-Path "$env:RUNNER_TEMP\mine\a.txt")

python -c "from revocamen.app import main; raise SystemExit(main(['--remove-copies']))"
Check 'the copies go when that is asked for' (-not (Test-Path $vault))
Check "the person's own file is still there after that" (Test-Path "$env:RUNNER_TEMP\mine\a.txt")
