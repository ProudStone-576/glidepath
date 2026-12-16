# Draws glidepath.ico (16 to 256 px, PNG frames) next to this script.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$sizes = 16, 24, 32, 48, 64, 128, 256
$frames = foreach ($size in $sizes) {
    $bitmap = New-Object System.Drawing.Bitmap $size, $size
    $g = [System.Drawing.Graphics]::FromImage($bitmap)
    $g.SmoothingMode = 'AntiAlias'
    $s = $size / 32.0
    $accent = New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(47, 107, 255))
    $g.FillEllipse($accent, 0.5 * $s, 0.5 * $s, 31 * $s, 31 * $s)
    $points = [System.Drawing.PointF[]]@(
        (New-Object System.Drawing.PointF (7 * $s), (15 * $s)),
        (New-Object System.Drawing.PointF (25 * $s), (8 * $s)),
        (New-Object System.Drawing.PointF (19 * $s), (25 * $s)),
        (New-Object System.Drawing.PointF (15.5 * $s), (17.5 * $s)))
    $g.FillPolygon([System.Drawing.Brushes]::White, $points)
    $g.Dispose()
    $stream = New-Object System.IO.MemoryStream
    $bitmap.Save($stream, [System.Drawing.Imaging.ImageFormat]::Png)
    $bitmap.Dispose()
    , $stream.ToArray()
}
$out = New-Object System.IO.MemoryStream
$w = New-Object System.IO.BinaryWriter $out
$w.Write([UInt16]0); $w.Write([UInt16]1); $w.Write([UInt16]$sizes.Count)
$offset = 6 + 16 * $sizes.Count
for ($i = 0; $i -lt $sizes.Count; $i++) {
    $dim = if ($sizes[$i] -ge 256) { 0 } else { $sizes[$i] }
    $w.Write([byte]$dim); $w.Write([byte]$dim); $w.Write([byte]0); $w.Write([byte]0)
    $w.Write([UInt16]1); $w.Write([UInt16]32)
    $w.Write([UInt32]$frames[$i].Length); $w.Write([UInt32]$offset)
    $offset += $frames[$i].Length
}
foreach ($frame in $frames) { $w.Write($frame) }
[System.IO.File]::WriteAllBytes((Join-Path $PSScriptRoot 'glidepath.ico'), $out.ToArray())
