#requires -Version 7.0
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Method,
    [string]$ParamsJson = '{}',
    [string]$Endpoint = 'http://127.0.0.1:8000/mcp',
    [string]$OutputPath
)

$ErrorActionPreference = 'Stop'
$headers = @{ Accept = 'application/json, text/event-stream' }
$sessionId = $null
$requestParams = $ParamsJson | ConvertFrom-Json -AsHashtable

function Send-McpRequest($Payload) {
    $body = $Payload | ConvertTo-Json -Depth 50 -Compress
    try {
        Invoke-WebRequest -Uri $Endpoint -Method Post -ContentType 'application/json' `
            -Headers $headers -Body $body -TimeoutSec 30
    } catch {
        throw "Unreal MCP request '$($Payload.method)' failed at ${Endpoint}: $($_.Exception.Message). Keep the project Editor open with MCP running and allow local socket access."
    }
}

try {
    $initial = Send-McpRequest @{
        jsonrpc = '2.0'; id = 1; method = 'initialize'
        params = @{
            protocolVersion = '2025-11-25'; capabilities = @{}
            clientInfo = @{ name = 'bastion-local-client'; version = '1.0' }
        }
    }
    $handshake = $initial.Content | ConvertFrom-Json
    if ($handshake.error) { throw ($handshake.error | ConvertTo-Json -Compress) }
    if (-not $handshake.result.protocolVersion) { throw 'MCP initialize did not return a protocol version.' }
    $headers['MCP-Protocol-Version'] = $handshake.result.protocolVersion
    $session = $initial.Headers['Mcp-Session-Id']
    if ($session) {
        $sessionId = [string]$session[0]
        $headers['Mcp-Session-Id'] = $sessionId
    }
    Send-McpRequest @{ jsonrpc = '2.0'; method = 'notifications/initialized' } | Out-Null

    $response = Send-McpRequest @{
        jsonrpc = '2.0'; id = 2; method = $Method; params = $requestParams
    }
    if ($OutputPath) {
        Set-Content -LiteralPath $OutputPath -Value $response.Content -Encoding utf8
    }
    $parsed = $response.Content | ConvertFrom-Json
    if ($parsed.error) { throw ($parsed.error | ConvertTo-Json -Compress) }
    if ($parsed.result.isError) { throw ($parsed.result | ConvertTo-Json -Depth 20 -Compress) }
    $response.Content
} finally {
    if ($sessionId) {
        try {
            Invoke-WebRequest -Uri $Endpoint -Method Delete -Headers $headers -TimeoutSec 5 | Out-Null
        } catch {
            Write-Warning "Unreal MCP session cleanup failed: $($_.Exception.Message)"
        }
    }
}
