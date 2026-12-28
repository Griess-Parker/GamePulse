param([int]$Seconds = 20, [string]$Out = "tools/probe_raw.log", [string]$Url = "ws://127.0.0.1:8001")
$ErrorActionPreference = "Stop"
$ws = New-Object System.Net.WebSockets.ClientWebSocket
$cts = New-Object System.Threading.CancellationTokenSource
$ws.ConnectAsync([Uri]$Url, $cts.Token).Wait()
Write-Output ("STATE=" + $ws.State)
$buf = New-Object byte[] 8192
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$lines = New-Object System.Collections.Generic.List[string]
$t0 = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
while ($sw.Elapsed.TotalSeconds -lt $Seconds) {
    $ms = New-Object System.IO.MemoryStream
    $task = $ws.ReceiveAsync((New-Object System.ArraySegment[byte] -ArgumentList (, $buf)), $cts.Token)
    while (-not $task.Wait(500)) { if ($sw.Elapsed.TotalSeconds -ge $Seconds) { break } }
    if (-not $task.IsCompleted) { break }
    $res = $task.Result
    $ms.Write($buf, 0, $res.Count)
    while (-not $res.EndOfMessage) {
        $res = $ws.ReceiveAsync((New-Object System.ArraySegment[byte] -ArgumentList (, $buf)), $cts.Token).Result
        $ms.Write($buf, 0, $res.Count)
    }
    $now = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
    $txt = [System.Text.Encoding]::UTF8.GetString($ms.ToArray())
    $lines.Add(("{0}`t{1}`t{2}`t{3}" -f $now, ($now - $t0), $res.MessageType, $txt))
}
try { $ws.CloseAsync([System.Net.WebSockets.WebSocketCloseStatus]::NormalClosure, "bye", $cts.Token).Wait(1000) } catch {}
[System.IO.File]::WriteAllLines($Out, $lines, (New-Object System.Text.UTF8Encoding($false)))
Write-Output ("COUNT=" + $lines.Count)
