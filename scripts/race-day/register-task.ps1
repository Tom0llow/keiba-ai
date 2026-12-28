<#
.SYNOPSIS
Registers or removes the scheduled task that captures race-day odds (ADR-059).

.DESCRIPTION
A person runs this script once, in a PowerShell started as administrator, from the checkout
used for operation. The task itself runs without administrator rights and starts this
checkout's .venv Python directly. No password is stored.

-LogonType S4U (default) also runs while nobody is signed in, for example after Windows
restarted for an update. -LogonType Interactive runs only while this user is signed in.

.EXAMPLE
pwsh -NoProfile -File scripts/race-day/register-task.ps1
pwsh -NoProfile -File scripts/race-day/register-task.ps1 -PrintOnly
pwsh -NoProfile -File scripts/race-day/register-task.ps1 -Unregister
#>
[CmdletBinding(DefaultParameterSetName = 'Register')]
param(
    [Parameter(ParameterSetName = 'Register')]
    [Parameter(ParameterSetName = 'Print')]
    [ValidateSet('S4U', 'Interactive')]
    [string] $LogonType = 'S4U',

    # Print the task definition without registering it.
    [Parameter(Mandatory, ParameterSetName = 'Print')]
    [switch] $PrintOnly,

    [Parameter(Mandatory, ParameterSetName = 'Unregister')]
    [switch] $Unregister
)

$ErrorActionPreference = 'Stop'
$taskPath = '\keiba-ai\'
$taskName = 'race-day-run'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()

if (-not $PrintOnly) {
    $principal = [Security.Principal.WindowsPrincipal] $identity
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Run this script in a PowerShell started as administrator.'
    }
}

if ($Unregister) {
    Unregister-ScheduledTask -TaskPath $taskPath -TaskName $taskName -Confirm:$false
    "removed: $taskPath$taskName"
    return
}

$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "The environment does not exist: $python. Run 'uv sync --locked' first."
}

$values = @{
    USER_ID    = $identity.User.Value
    LOGON_TYPE = if ($LogonType -eq 'S4U') { 'S4U' } else { 'InteractiveToken' }
    PYTHON     = $python
    ROOT       = $root
}
$xml = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'race-day-run.xml') -Raw -Encoding utf8
foreach ($name in $values.Keys) {
    $xml = $xml.Replace("{{$name}}", [Security.SecurityElement]::Escape($values[$name]))
}

if ($PrintOnly) {
    $xml
    return
}

Register-ScheduledTask -TaskPath $taskPath -TaskName $taskName -Xml $xml -Force | Out-Null
"registered: $taskPath$taskName ($LogonType)"
