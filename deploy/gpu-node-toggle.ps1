<#
.SYNOPSIS
    Generic On-Demand GPU Node Toggle Script (Windows PowerShell 5.1+ / 7+)

.DESCRIPTION
    Calls the Dedicated Agent Orchestrator pause/resume/drain/status endpoints
    using a scoped API key (recommended scopes: read,control).

.EXAMPLE
    $env:ORCHESTRATOR_URL = "https://orchestrator.lan.example"
    $env:ORCHESTRATOR_API_KEY = "orch_..."
    $env:ORCHESTRATOR_RESOURCE_ID = "node-2-gaming-pc"
    .\gpu-node-toggle.ps1 -Action drain-then-pause -Reason "Launching game"
#>

[CmdletBinding()]
param(
    [ValidateSet("status", "pause", "resume", "drain", "drain-then-pause", "toggle")]
    [string]$Action = "status",

    [string]$Url = $env:ORCHESTRATOR_URL,
    [string]$ApiKey = $env:ORCHESTRATOR_API_KEY,
    [string]$ResourceId = $env:ORCHESTRATOR_RESOURCE_ID,
    [string]$Reason = "on-demand gaming/work toggle",
    [int]$TimeoutSeconds = 60,
    [switch]$Insecure
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($Url) -or [string]::IsNullOrWhiteSpace($ApiKey) -or [string]::IsNullOrWhiteSpace($ResourceId)) {
    throw "Url (ORCHESTRATOR_URL), ApiKey (ORCHESTRATOR_API_KEY), and ResourceId (ORCHESTRATOR_RESOURCE_ID) are required."
}

$BaseUrl = $Url.TrimEnd("/")
$Headers = @{
    "Authorization" = "Bearer $ApiKey"
    "Content-Type"  = "application/json"
}

if ($Insecure -and $PSVersionTable.PSVersion.Major -lt 6) {
    [System.Net.ServicePointManager]::ServerCertificateValidationCallback = { $true }
}

function Invoke-OrchRequest {
    param(
        [string]$Method,
        [string]$Path,
        [hashtable]$Body = $null
    )
    $params = @{
        Method  = $Method
        Uri     = "$BaseUrl$Path"
        Headers = $Headers
    }
    if ($Body -ne $null) {
        $params["Body"] = ($Body | ConvertTo-Json -Compress)
    }
    if ($Insecure -and $PSVersionTable.PSVersion.Major -ge 6) {
        $params["SkipCertificateCheck"] = $true
    }
    return Invoke-RestMethod @params
}

function Write-Status($Data) {
    $active = 0
    if ($Data.runtime_usage -and $null -ne $Data.runtime_usage.active_requests) {
        $active = $Data.runtime_usage.active_requests
    }
    Write-Output "resource=$ResourceId state=$($Data.state) paused=$($Data.paused) active_requests=$active"
}

$ResPath = "/api/resources/$ResourceId"

switch ($Action) {
    "status" {
        $resp = Invoke-OrchRequest -Method "GET" -Path $ResPath
        Write-Status $resp
    }
    "pause" {
        $resp = Invoke-OrchRequest -Method "POST" -Path "$ResPath/pause" -Body @{ reason = $Reason }
        Write-Status $resp
    }
    "resume" {
        $resp = Invoke-OrchRequest -Method "POST" -Path "$ResPath/resume"
        Write-Status $resp
    }
    "drain" {
        $resp = Invoke-OrchRequest -Method "POST" -Path "$ResPath/drain" -Body @{ reason = $Reason }
        Write-Status $resp
    }
    "drain-then-pause" {
        Invoke-OrchRequest -Method "POST" -Path "$ResPath/drain" -Body @{ reason = $Reason } | Out-Null
        Write-Output "Draining $ResourceId (timeout ${TimeoutSeconds}s)..."
        $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
        while ($true) {
            $resp = Invoke-OrchRequest -Method "GET" -Path $ResPath
            $active = 0
            if ($resp.runtime_usage -and $null -ne $resp.runtime_usage.active_requests) {
                $active = [int]$resp.runtime_usage.active_requests
            }
            if ($active -eq 0) {
                break
            }
            if ((Get-Date) -ge $deadline) {
                Write-Warning "Drain timeout reached with $active active request(s); pausing anyway."
                break
            }
            Start-Sleep -Seconds 2
        }
        $resp = Invoke-OrchRequest -Method "POST" -Path "$ResPath/pause" -Body @{ reason = $Reason }
        Write-Status $resp
    }
    "toggle" {
        $resp = Invoke-OrchRequest -Method "GET" -Path $ResPath
        if ($resp.paused) {
            $resp = Invoke-OrchRequest -Method "POST" -Path "$ResPath/resume"
        } else {
            $resp = Invoke-OrchRequest -Method "POST" -Path "$ResPath/pause" -Body @{ reason = $Reason }
        }
        Write-Status $resp
    }
}
