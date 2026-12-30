# 多连接分块下载 NapCat.Shell.Windows.Node.zip（v4.18.42 社区存档），断点续传 + sha256 校验
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$vendor = Join-Path $root 'vendor'
New-Item -ItemType Directory -Force -Path $vendor | Out-Null
$total = 124162399
$expectedSha = '77397ac38d66f46383e48f08f35d5f9d37ec575c22069f62d6c600e73b4521ed'
$final = Join-Path $vendor 'NapCat.Shell.Windows.Node.zip'
$partial = "$final.partial"
if ((Test-Path $final) -and -not (Test-Path $partial)) { Move-Item $final $partial }
$have = if (Test-Path $partial) { (Get-Item $partial).Length } else { 0 }
if ($have -gt $total) { throw "partial larger than expected: $have" }
$targets = @(
  'https://github.com/XingYunStar/NapCatQQ/releases/download/v4.18.42/NapCat.Shell.Windows.Node.zip',
  'https://github.com/kongdaokeji/NapCatQQ/releases/download/v4.18.42/NapCat.Shell.Windows.Node.zip'
)
$mirrors = @('https://ghproxy.net/', 'https://gh.monlor.com/')
$curl = (Get-Command curl.exe).Source

$chunk = 6MB
$parts = @()
$idx = 0
$start = $have
while ($start -lt $total) {
  $end = [Math]::Min($start + $chunk - 1, $total - 1)
  $out = Join-Path $vendor ("dl_part_{0:d2}.bin" -f $idx)
  $expected = $end - $start + 1
  if (-not ((Test-Path $out) -and ((Get-Item $out).Length -eq $expected))) {
    $mirror = $mirrors[$idx % $mirrors.Count]
    $url = $mirror + $targets[($idx % 2)]
    $args = @('-sS', '-L', '--retry', '10', '--retry-delay', '2', '--retry-all-errors', '--max-time', '900', '-r', "$start-$end", '-o', $out, $url)
    $p = Start-Process -FilePath $curl -ArgumentList $args -PassThru -WindowStyle Hidden
    $parts += [pscustomobject]@{ idx = $idx; start = $start; end = $end; out = $out; expected = $expected; proc = $p }
  }
  $idx++
  $start = $end + 1
}
Write-Output "chunks launched: $($parts.Count), prefix bytes: $have"
$lastReport = Get-Date
while ($true) {
  $running = @($parts | Where-Object { -not $_.proc.HasExited })
  if ($running.Count -eq 0) { break }
  $now = Get-Date
  if (($now - $lastReport).TotalSeconds -ge 20) {
    $bytes = 0
    foreach ($p in $parts) { if (Test-Path $p.out) { $bytes += [Math]::Min((Get-Item $p.out).Length, $p.expected) } }
    $pct = [Math]::Round((($have + $bytes) / $total) * 100, 1)
    Write-Output ("[{0:HH:mm:ss}] {1} MB / {2} MB ({3}%) running={4}" -f $now, [Math]::Round(($have + $bytes) / 1MB, 1), [Math]::Round($total / 1MB, 1), $pct, $running.Count)
    $lastReport = $now
  }
  Start-Sleep -Seconds 2
}
# 校验每个分块
$bad = @()
foreach ($p in $parts) {
  $ok = (Test-Path $p.out) -and ((Get-Item $p.out).Length -eq $p.expected)
  if (-not $ok) { $bad += $p }
}
if ($bad.Count -gt 0) {
  Write-Output "retrying bad chunks: $($bad.Count)"
  foreach ($p in $bad) {
    $mirror = $mirrors[($mirrors.Count - 1) - ($p.idx % $mirrors.Count)]
    $url = $mirror + $targets[($p.idx % 2)]
    & $curl -sS -L --retry 10 --retry-delay 2 --retry-all-errors --max-time 900 -r "$($p.start)-$($p.end)" -o $p.out $url
    if (-not ((Test-Path $p.out) -and ((Get-Item $p.out).Length -eq $p.expected))) { throw "chunk $($p.idx) failed" }
  }
}
# 合并
$outStream = [IO.File]::Open($final, [IO.FileMode]::Create, [IO.FileAccess]::Write)
try {
  foreach ($src in @($partial) + @($parts | ForEach-Object { $_.out })) {
    $in = [IO.File]::OpenRead($src)
    try { $in.CopyTo($outStream) } finally { $in.Dispose() }
  }
} finally { $outStream.Dispose() }
$size = (Get-Item $final).Length
$sha = (Get-FileHash $final -Algorithm SHA256).Hash.ToLower()
Write-Output "final size=$size expected=$total"
Write-Output "sha256=$sha match=$($sha -eq $expectedSha)"
if ($size -ne $total -or $sha -ne $expectedSha) { exit 2 }
Remove-Item $partial -ErrorAction SilentlyContinue
Get-ChildItem $vendor -Filter 'dl_part_*.bin' | Remove-Item -ErrorAction SilentlyContinue
Write-Output 'DOWNLOAD_OK'
