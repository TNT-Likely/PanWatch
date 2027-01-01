# Run only in a disposable Windows test guest. No socket-sharing options are set.
param([Parameter(Mandatory)][string]$Report)
$ErrorActionPreference = 'Stop'

function New-LoopbackTcpSocket {
    return [Net.Sockets.Socket]::new(
        [Net.Sockets.AddressFamily]::InterNetwork,
        [Net.Sockets.SocketType]::Stream,
        [Net.Sockets.ProtocolType]::Tcp
    )
}

function Try-LoopbackBind([int]$Port) {
    $second = New-LoopbackTcpSocket
    try {
        $second.Bind([Net.IPEndPoint]::new([Net.IPAddress]::Loopback, $Port))
        $second.Listen(4)
        return [ordered]@{ success = $true }
    } catch [Net.Sockets.SocketException] {
        return [ordered]@{ success = $false; winsock_error = $_.Exception.NativeErrorCode }
    } finally {
        $second.Dispose()
    }
}

function Test-Lifecycle([bool]$DeferPeerClose) {
    $listener = New-LoopbackTcpSocket
    $peer = New-LoopbackTcpSocket
    $server = $null
    try {
        $reuseAddress = [bool]$listener.GetSocketOption(
            [Net.Sockets.SocketOptionLevel]::Socket, [Net.Sockets.SocketOptionName]::ReuseAddress
        )
        $exclusiveAddress = $listener.ExclusiveAddressUse
        $listener.Bind([Net.IPEndPoint]::new([Net.IPAddress]::Loopback, 0))
        $listener.Listen(4)
        $port = $listener.LocalEndPoint.Port
        $liveProbe = Try-LoopbackBind $port

        $peer.Connect([Net.IPEndPoint]::new([Net.IPAddress]::Loopback, $port))
        $server = $listener.Accept()
        $response = [Text.Encoding]::ASCII.GetBytes("HTTP/1.1 204 No Content`r`nConnection: close`r`n`r`n")
        $sent = $server.Send($response)
        if ($sent -ne $response.Length) { throw 'Unexpected short fixture response' }
        $server.Shutdown([Net.Sockets.SocketShutdown]::Send)
        $buffer = [byte[]]::new(1024)
        $peer.ReceiveTimeout = 3000
        do { $received = $peer.Receive($buffer) } while ($received -gt 0)
        if (-not $DeferPeerClose) {
            $peer.Dispose()
            $peer = $null
        }

        $server.Dispose()
        $server = $null
        $listener.Dispose()
        $listener = $null
        $firstAttempt = Try-LoopbackBind $port
        $observedStates = @(
            Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort $port -ErrorAction SilentlyContinue |
                ForEach-Object { $_.State.ToString() }
        )
        $afterPeerDisposal = $null
        if ($DeferPeerClose) {
            $peer.Dispose()
            $peer = $null
            $afterPeerDisposal = Try-LoopbackBind $port
        }
        return [ordered]@{
            defer_peer_close = $DeferPeerClose
            default_reuse_address = $reuseAddress
            default_exclusive_address_use = $exclusiveAddress
            live_listener_competing_bind = $liveProbe
            same_port_after_listener_close = $firstAttempt
            states_after_first_rebind_attempt = $observedStates
            same_port_after_peer_disposal = $afterPeerDisposal
        }
    } finally {
        if ($server) { $server.Dispose() }
        if ($peer) { $peer.Dispose() }
        if ($listener) { $listener.Dispose() }
    }
}

[ordered]@{
    scope = 'Disposable WinSock TCP lifecycle with default bind options and explicit server-side FIN'
    windows_version = [Environment]::OSVersion.Version.ToString()
    results = @((Test-Lifecycle $false), (Test-Lifecycle $true))
} | ConvertTo-Json -Depth 6 | Set-Content -Encoding UTF8 -LiteralPath $Report
