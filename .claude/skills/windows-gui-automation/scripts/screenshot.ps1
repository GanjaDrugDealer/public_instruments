<#
.SYNOPSIS
Снимает все мониторы: виртуальный экран целиком и каждый монитор отдельно, в PNG.

.DESCRIPTION
Запускай в интерактивном сеансе пользователя (не из Планировщика без входа):
без рабочего стола снимок будет чёрным или упадёт. Процесс делается
DPI-осведомлённым до чтения геометрии, поэтому координаты и размеры —
в физических пикселях, как у pywinauto с SetProcessDpiAwareness(2).
Мышь и окна не трогает. Печатает путь и границы каждого файла.

.PARAMETER OutDir
Папка для снимков (создаётся при отсутствии). Обязательный.

.PARAMETER Prefix
Начало имён файлов. По умолчанию — время снимка yyyyMMdd-HHmmss.

.EXAMPLE
powershell -NoProfile -ExecutionPolicy Bypass -File screenshot.ps1 -OutDir "$env:TEMP\shots"
#>
param(
    [Parameter(Mandatory = $true)][string]$OutDir,
    [string]$Prefix = (Get-Date -Format 'yyyyMMdd-HHmmss')
)
$ErrorActionPreference = 'Stop'

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class ShotDpi {
    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    public static void Enable() {
        try { if (SetProcessDpiAwarenessContext(new IntPtr(-4))) return; } catch (EntryPointNotFoundException) { }
        SetProcessDPIAware();
    }
}
'@
[ShotDpi]::Enable()  # до загрузки WinForms, иначе границы будут в логических пикселях
Add-Type -AssemblyName System.Windows.Forms, System.Drawing

function Save-Region([System.Drawing.Rectangle]$Rect, [string]$Path) {
    $bmp = New-Object System.Drawing.Bitmap $Rect.Width, $Rect.Height
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    try {
        $g.CopyFromScreen($Rect.Location, [System.Drawing.Point]::Empty, $Rect.Size)
        $bmp.Save($Path, [System.Drawing.Imaging.ImageFormat]::Png)
    } finally { $g.Dispose(); $bmp.Dispose() }
    "{0}`t{1},{2} {3}x{4}" -f $Path, $Rect.X, $Rect.Y, $Rect.Width, $Rect.Height
}

try {
    New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
    $dir = (Resolve-Path -LiteralPath $OutDir).Path
    $virtual = [System.Windows.Forms.SystemInformation]::VirtualScreen
    Save-Region $virtual (Join-Path $dir "$Prefix-all.png")
    $i = 0
    foreach ($s in [System.Windows.Forms.Screen]::AllScreens) {
        $i++
        $tag = if ($s.Primary) { 'primary' } else { 'secondary' }
        Save-Region $s.Bounds (Join-Path $dir "$Prefix-screen$i-$tag.png")
    }
} catch {
    [Console]::Error.WriteLine("screenshot.ps1: снимок не удался: $($_.Exception.Message). Нужен интерактивный сеанс с рабочим столом.")
    exit 1
}
