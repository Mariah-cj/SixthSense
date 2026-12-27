# Install or update the SixthSense Antigravity Plugin bundle cleanly (portable across machines).
param(
    [string]$TargetDir = "$env:USERPROFILE\.gemini\config\plugins\sixthsense",
    [switch]$UpdateUserMcpConfig
)
$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path "$PSScriptRoot\..").Path
$RepoPlugin = Join-Path $RepoRoot "plugin"
$VenvMcp = Join-Path $RepoRoot ".venv\Scripts\sixthsense-mcp.exe"
$VenvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$McpCmd = if (Test-Path $VenvMcp) { $VenvMcp } else { "sixthsense-mcp" }
$PyCmd = if (Test-Path $VenvPy) { $VenvPy } else { "python" }
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
Get-ChildItem -Path $TargetDir -Force | Remove-Item -Recurse -Force
Copy-Item -Path "$RepoPlugin\*" -Destination $TargetDir -Recurse -Force

# Render machine-local executable paths into the installed copy (never mutating the repo templates)
$mcpCfg = Get-Content (Join-Path $TargetDir "mcp_config.json") -Raw -Encoding UTF8 | ConvertFrom-Json
$mcpCfg.mcpServers.sixthsense.command = $McpCmd
$envObj = $mcpCfg.mcpServers.sixthsense.env
$envObj | Add-Member -NotePropertyName "SIXTHSENSE_LESSONS_DB" -NotePropertyValue "$env:USERPROFILE\.sixthsense\lessons.db" -Force
if ($env:OLLAMA_MODELS) {
    $envObj | Add-Member -NotePropertyName "OLLAMA_MODELS" -NotePropertyValue $env:OLLAMA_MODELS -Force
}
[System.IO.File]::WriteAllText((Join-Path $TargetDir "mcp_config.json"), ($mcpCfg | ConvertTo-Json -Depth 10) + "`n", $Utf8NoBom)

$hooksPath = Join-Path $TargetDir "hooks.json"
if (Test-Path $hooksPath) {
    $hooksRaw = [System.IO.File]::ReadAllText($hooksPath, [System.Text.Encoding]::UTF8)
    $hooksRaw = $hooksRaw.Replace('"python .\\hooks\\guard.py"', ('"' + $PyCmd.Replace('\', '\\') + ' .\\hooks\\guard.py"'))
    [System.IO.File]::WriteAllText($hooksPath, $hooksRaw, $Utf8NoBom)
}

Write-Output "Installed SixthSense plugin to $TargetDir (mcp=$McpCmd)"

if ($UpdateUserMcpConfig) {
    $mcpCfgPath = "$env:USERPROFILE\.gemini\config\mcp_config.json"
    if (Test-Path $mcpCfgPath) {
        $raw = Get-Content $mcpCfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($raw.mcpServers -and ($raw.mcpServers.PSObject.Properties.Name -contains 'sixthsense')) {
            $raw.mcpServers.PSObject.Properties.Remove('sixthsense')
            $json = $raw | ConvertTo-Json -Depth 10
            [System.IO.File]::WriteAllText($mcpCfgPath, $json + "`n", $Utf8NoBom)
            Write-Output "Removed duplicate 'sixthsense' entry from $mcpCfgPath (now managed by plugin)."
        }
    }
}
