# Crop a screenshot and draw numbered red boxes on it.
# -Boxes: "x,y,w,h,label;x,y,w,h,label" in ORIGINAL image pixels (label optional).
# -Crop:  "x,y,w,h" in original pixels (optional). -Width: final width in px (optional).
# Example: .\annotate.ps1 -In shot.jpg -Out ..\img\02-folder.png -Crop '0,0,800,500' -Boxes '6,132,180,24,1;200,425,592,62,2'
param([string]$In, [string]$Out, [string]$Boxes = '', [string]$Crop = '', [int]$Width = 0)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$src = [System.Drawing.Image]::FromFile($In)
if ($Crop) { $c = $Crop.Split(',') | ForEach-Object { [int]$_ } } else { $c = @(0, 0, $src.Width, $src.Height) }
$bmp = New-Object System.Drawing.Bitmap $c[2], $c[3]
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.SmoothingMode = 'AntiAlias'; $g.InterpolationMode = 'HighQualityBicubic'; $g.TextRenderingHint = 'AntiAliasGridFit'
$g.DrawImage($src, (New-Object System.Drawing.Rectangle 0, 0, $c[2], $c[3]), $c[0], $c[1], $c[2], $c[3], [System.Drawing.GraphicsUnit]::Pixel)
$red = [System.Drawing.Color]::FromArgb(255, 220, 38, 38)
$pen = New-Object System.Drawing.Pen $red, 3
$brush = New-Object System.Drawing.SolidBrush $red
$font = New-Object System.Drawing.Font 'Segoe UI', 13, ([System.Drawing.FontStyle]::Bold), ([System.Drawing.GraphicsUnit]::Pixel)
$fmt = New-Object System.Drawing.StringFormat; $fmt.Alignment = 'Center'; $fmt.LineAlignment = 'Center'
foreach ($b in ($Boxes.Split(';') | Where-Object { $_.Trim() })) {
    $p = $b.Split(',')
    $x = [int]$p[0] - $c[0]; $y = [int]$p[1] - $c[1]; $w = [int]$p[2]; $h = [int]$p[3]
    $path = New-Object System.Drawing.Drawing2D.GraphicsPath; $r = 8
    $path.AddArc($x, $y, $r, $r, 180, 90); $path.AddArc($x + $w - $r, $y, $r, $r, 270, 90)
    $path.AddArc($x + $w - $r, $y + $h - $r, $r, $r, 0, 90); $path.AddArc($x, $y + $h - $r, $r, $r, 90, 90); $path.CloseFigure()
    $g.DrawPath($pen, $path)
    if ($p.Count -ge 5 -and $p[4]) {
        # number circle sits just outside the box: left side if there is room, otherwise right side
        $d = 24; $cy = [Math]::Max(0, $y + $h / 2 - $d / 2)
        if ($x - $d - 5 -ge 0) { $cx = $x - $d - 5 } else { $cx = [Math]::Min($c[2] - $d, $x + $w + 5) }
        $g.FillEllipse($brush, $cx, $cy, $d, $d)
        $g.DrawString($p[4], $font, [System.Drawing.Brushes]::White, (New-Object System.Drawing.RectangleF $cx, $cy, $d, $d), $fmt)
    }
}
$final = $bmp
if ($Width -gt 0 -and $Width -lt $bmp.Width) {
    $h2 = [int]($bmp.Height * $Width / $bmp.Width)
    $final = New-Object System.Drawing.Bitmap $Width, $h2
    $g2 = [System.Drawing.Graphics]::FromImage($final); $g2.InterpolationMode = 'HighQualityBicubic'
    $g2.DrawImage($bmp, 0, 0, $Width, $h2); $g2.Dispose()
}
New-Item -ItemType Directory -Force -Path (Split-Path $Out) | Out-Null
$final.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $src.Dispose()
"saved $Out ($($final.Width)x$($final.Height))"
