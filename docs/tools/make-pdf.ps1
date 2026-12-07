# 把 維運手冊.md 與 同仁使用說明.md 匯出成 PDF（用 Microsoft Edge 列印，不必另裝軟體；需要網路載入 marked）。
# 用法：powershell -ExecutionPolicy Bypass -File .\docs\tools\make-pdf.ps1
# 截圖放在 docs\img\；用 annotate.ps1 加紅框與編號，pdf2png.ps1 可把 PDF 轉成圖片檢查版面。
param(
    [string]$SrcDir = (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent),
    [string]$OutDir = (Join-Path ([Environment]::GetFolderPath('Desktop')) 'AI Hub 文件'),
    [string]$WorkDir = (Join-Path $env:TEMP 'ai-hub-pdf')
)
New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null
$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$edge = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
$date = Get-Date -Format 'yyyy-MM-dd'
$srcUrl = 'file:///' + ($SrcDir -replace '\\', '/').TrimEnd('/') + '/'

$docs = @(
    @{ Src = '維運手冊.md'; Out = 'AI Hub 維運手冊.pdf'; Class = 'manual' },
    @{ Src = '同仁使用說明.md'; Out = 'AI Hub 同仁使用說明.pdf'; Class = 'guide' }
)

$css = @'
@page { size: A4; margin: 16mm 15mm 16mm 15mm;
  @bottom-center { content: counter(page) " / " counter(pages); font: 9pt "Microsoft JhengHei", sans-serif; color: #777; } }
html { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body { font-family: "Microsoft JhengHei UI", "Microsoft JhengHei", "Segoe UI", sans-serif; font-size: 10.5pt; line-height: 1.6; color: #1d1d1f; margin: 0; }
body.guide { font-size: 10pt; line-height: 1.5; }
h1 { font-size: 22pt; margin: 0 0 2pt; color: #12355b; }
.updated { color: #666; font-size: 9pt; margin: 0 0 12pt; }
h2 { font-size: 15pt; color: #12355b; border-bottom: 2px solid #12355b; padding-bottom: 3pt; margin: 18pt 0 8pt; break-after: avoid; }
h3 { font-size: 12pt; color: #1f4e79; margin: 14pt 0 6pt; break-after: avoid; }
body.manual h2 { break-before: page; margin-top: 0; }
body.manual h2.first { break-before: auto; margin-top: 18pt; }
p, li { orphans: 2; widows: 2; }
ul, ol { padding-left: 20pt; margin: 4pt 0 8pt; }
li { margin: 2pt 0; }
table { border-collapse: collapse; width: 100%; margin: 6pt 0 10pt; font-size: 9.5pt; }
th, td { border: 1px solid #c8ccd2; padding: 2.5pt 6pt; line-height: 1.45; text-align: left; vertical-align: top; }
th { background: #e8eef5; font-weight: bold; }
tr { break-inside: avoid; }
code { font-family: Consolas, "Microsoft JhengHei", monospace; font-size: 9pt; background: #f1f3f5; padding: 0 3pt; border-radius: 3px; word-break: keep-all; overflow-wrap: break-word; }
pre { background: #f4f6f8; border: 1px solid #d6dbe0; border-left: 4px solid #1f4e79; padding: 6pt 8pt; margin: 6pt 0 10pt; white-space: pre-wrap; overflow-wrap: anywhere; break-inside: avoid; }
pre code { background: none; padding: 0; font-size: 9pt; }
blockquote { margin: 8pt 0; padding: 6pt 10pt; background: #fff8e1; border-left: 4px solid #f0b400; }
blockquote p { margin: 0; }
hr { display: none; }
a { color: #1f4e79; text-decoration: none; }
strong { color: #000; }
img { display: block; max-width: 100%; margin: 6pt 0 10pt; border: 1px solid #c8ccd2; border-radius: 6px; break-inside: avoid; }
.pair { display: flex; gap: 10pt; align-items: flex-start; margin: 6pt 0 10pt; break-inside: avoid; }
.pair img { margin: 0; min-width: 0; }
body.guide h2 { margin-top: 16pt; }
body.guide pre { break-inside: avoid; font-size: 9pt; }
body.guide table { break-inside: avoid; }
.keep { break-inside: avoid; }
body.guide blockquote { font-size: 10.5pt; }
'@

foreach ($d in $docs) {
    $md = [IO.File]::ReadAllText((Join-Path $SrcDir $d.Src), [Text.Encoding]::UTF8)
    $mdJson = ($md | ConvertTo-Json -Compress) -replace '</', '<\/'
    $html = @"
<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8"><title>$([IO.Path]::GetFileNameWithoutExtension($d.Out))</title>
<style>$css</style>
<script src="https://cdn.jsdelivr.net/npm/marked@12.0.2/marked.min.js"></script>
</head><body class="$($d.Class)"><main id="c"></main>
<script>
const md = $mdJson;
const c = document.getElementById('c');
c.innerHTML = marked.parse(md, { gfm: true });
const h1 = c.querySelector('h1');
if (h1) { const p = document.createElement('p'); p.className = 'updated'; p.textContent = '更新日期：$date'; h1.after(p); }
c.querySelectorAll('img').forEach(i => {
  const s = i.getAttribute('src'); if (!/^[a-z]+:/i.test(s)) i.src = '$srcUrl' + s;
  // every screenshot at the same print scale, so the UI looks the same size everywhere
  i.addEventListener('load', () => { i.style.width = Math.round(i.naturalWidth * 0.85) + 'px'; });
});
// keep each screenshot on the same page as the steps (and heading) right before it
[...c.querySelectorAll('.pair, p > img')].map(e => e.classList.contains('pair') ? e : e.parentElement).forEach(f => {
  const grp = [f]; let p = f.previousElementSibling;
  while (p && grp.length < 4 && /^(OL|UL|H2|H3|P)$/.test(p.tagName) && !p.querySelector('img') && !(p.tagName === 'P' && p.textContent.length > 60)) {
    grp.unshift(p); if (p.tagName === 'H2') break; p = p.previousElementSibling;
  }
  if (grp.length > 1) { const d = document.createElement('div'); d.className = 'keep'; grp[0].before(d); grp.forEach(x => d.appendChild(x)); }
});
c.querySelectorAll('pre').forEach(pre => { const p = pre.previousElementSibling; if (p && p.tagName === 'P' && p.textContent.length < 90) { const d = document.createElement('div'); d.className = 'keep'; p.before(d); d.append(p, pre); } });
const firstH2 = c.querySelector('h2'); if (firstH2) firstH2.classList.add('first');
c.querySelectorAll('h2, h3').forEach(h => { const m = h.textContent.match(/^(\d+(?:\.\d+)?)[.\s]/); if (m) h.id = 's' + m[1]; });
c.querySelectorAll('td').forEach(td => { if (/^[\d.、]+$/.test(td.textContent.trim())) td.innerHTML = td.textContent.replace(/\d+\.\d+/g, n => document.getElementById('s' + n) ? '<a href="#s' + n + '">' + n + '</a>' : n); });
document.title = document.title;
</script></body></html>
"@
    $htmlName = if ($d.Html) { $d.Html } else { $d.Class }
    $htmlPath = Join-Path $WorkDir ($htmlName + '.html')
    [IO.File]::WriteAllText($htmlPath, $html, $utf8)
    $pdfPath = Join-Path $OutDir $d.Out
    if (Test-Path $pdfPath) { Remove-Item $pdfPath -Force }
    $profile = Join-Path $WorkDir 'edge-profile'
    $args = @('--headless=new', '--disable-gpu', '--no-first-run', "--user-data-dir=`"$profile`"", '--no-pdf-header-footer',
        '--virtual-time-budget=15000', "--print-to-pdf=`"$pdfPath`"", ('"file:///' + ($htmlPath -replace '\\', '/') + '"'))
    $p = Start-Process -FilePath $edge -ArgumentList $args -Wait -PassThru -WindowStyle Hidden
    if (-not (Test-Path $pdfPath)) { throw "PDF not created for $($d.Src) (exit $($p.ExitCode))" }
    Write-Host ("{0}  {1:N0} KB" -f $pdfPath, ((Get-Item $pdfPath).Length / 1KB))
}
