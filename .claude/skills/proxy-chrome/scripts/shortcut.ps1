param([Parameter(Mandatory=$true)][string]$Destination)
$ErrorActionPreference = 'Stop'
# Windows PowerShell 5.1 has no [IO.Path]::IsPathFullyQualified: accept only C:\... or \\server\share\...
$absolute = [IO.Path]::IsPathRooted($Destination) -and ($Destination -match '^([A-Za-z]:\\|\\\\[^\\]+\\[^\\]+\\)')
if (-not $absolute -or [IO.Path]::GetExtension($Destination) -ne '.lnk' -or (Test-Path -LiteralPath $Destination)) {
    throw 'Choose an unused absolute .lnk path, for example C:\Folder\Proxy Chrome.lnk'
}
$python = (Get-Command python.exe).Source
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($Destination)
$link.TargetPath = $python
$link.Arguments = '-B -X utf8 "' + (Join-Path $PSScriptRoot 'browser.py') + '" start'
$link.WindowStyle = 7
$link.Save()
if (!(Test-Path -LiteralPath $Destination)) { throw 'Shortcut missing' }
