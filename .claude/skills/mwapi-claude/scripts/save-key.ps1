# Run interactively under the Windows account that will call MWAPI.
$ErrorActionPreference = 'Stop'
if (-not $env:LOCALAPPDATA) {
    throw 'LOCALAPPDATA is unavailable.'
}

$secret = Read-Host 'MWAPI API key' -AsSecureString
if ($secret.Length -eq 0) {
    throw 'No key entered.'
}

$directory = Join-Path $env:LOCALAPPDATA 'MWAPI'
$destination = Join-Path $directory 'api-key.xml'
[IO.Directory]::CreateDirectory($directory) | Out-Null
$temporary = Join-Path $directory ([Guid]::NewGuid().ToString() + '.tmp')
try {
    $secret | Export-Clixml -LiteralPath $temporary
    if ([IO.File]::Exists($destination)) {
        [IO.File]::Replace($temporary, $destination, [NullString]::Value)
    } else {
        [IO.File]::Move($temporary, $destination)
    }
    Write-Host 'MWAPI API key saved for this Windows user.'
} finally {
    $secret.Dispose()
    [IO.File]::Delete($temporary)
}
