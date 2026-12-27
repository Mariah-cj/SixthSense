# Idempotent multi-host MCP sync for SixthSense v2.1 (Antigravity / Codex / Trae CN / DSH / VS Code).
# Preserves all existing user MCP entries and creates timestamped .bak backups before modifying existing files.
param(
    [string[]]$Hosts = @("antigravity", "codex", "trae", "dsh", "vscode")
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path "$PSScriptRoot\..").Path
$McpExe = Join-Path $RepoRoot ".venv\Scripts\sixthsense-mcp.exe"
if (-not (Test-Path $McpExe)) {
    throw "Missing sixthsense-mcp.exe at $McpExe"
}

$EnvMap = [ordered]@{
    PYTHONUTF8              = "1"
    SIXTHSENSE_LESSONS_DB   = "$env:USERPROFILE\.sixthsense\lessons.db"
    SIXTHSENSE_VISUAL_MODEL = if ($env:SIXTHSENSE_VISUAL_MODEL) { $env:SIXTHSENSE_VISUAL_MODEL } else { "qwen3-vl:4b-instruct" }
}
if ($env:OLLAMA_MODELS) {
    $EnvMap["OLLAMA_MODELS"] = $env:OLLAMA_MODELS
}

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$Stamp = Get-Date -Format "yyyyMMdd-HHmmss"

function Backup-IfExists([string]$Path) {
    if (Test-Path $Path) {
        Copy-Item -Path $Path -Destination "$Path.bak-$Stamp" -Force
    }
}

$summary = @()

foreach ($h in $Hosts) {
    $key = $h.Trim().ToLowerInvariant()
    switch ($key) {
        "antigravity" {
            & "$PSScriptRoot\install_antigravity_plugin.ps1" | Out-Null
            $summary += [pscustomobject]@{ Host = "Antigravity"; Status = "synced"; Path = "$env:USERPROFILE\.gemini\config\plugins\sixthsense" }
        }
        "codex" {
            $cfg = "$env:USERPROFILE\.codex\config.toml"
            if (-not (Test-Path $cfg)) {
                $summary += [pscustomobject]@{ Host = "Codex"; Status = "skipped (not found)"; Path = $cfg }
                continue
            }
            $raw = [System.IO.File]::ReadAllText($cfg, [System.Text.Encoding]::UTF8)
            if ($raw -match '(?m)^\[mcp_servers\.sixthsense\]\s*$') {
                $summary += [pscustomobject]@{ Host = "Codex"; Status = "already configured"; Path = $cfg }
                continue
            }
            Backup-IfExists $cfg
            $ollamaLine = if ($env:OLLAMA_MODELS) { "OLLAMA_MODELS = '$($env:OLLAMA_MODELS)'`n" } else { "" }
            $block = @"

[mcp_servers.sixthsense]
command = '$McpExe'
args = []

[mcp_servers.sixthsense.env]
PYTHONUTF8 = "1"
${ollamaLine}SIXTHSENSE_LESSONS_DB = '$($EnvMap.SIXTHSENSE_LESSONS_DB)'
SIXTHSENSE_VISUAL_MODEL = "$($EnvMap.SIXTHSENSE_VISUAL_MODEL)"
"@
            [System.IO.File]::WriteAllText($cfg, $raw.TrimEnd() + "`n" + $block.TrimStart() + "`n", $Utf8NoBom)
            $summary += [pscustomobject]@{ Host = "Codex"; Status = "added"; Path = $cfg }
        }
        "trae" {
            $targets = @()
            foreach ($dirName in @("Trae CN", "Trae SOLO CN")) {
                $userDir = Join-Path $env:APPDATA "$dirName\User"
                if (Test-Path $userDir) {
                    $targets += (Join-Path $userDir "mcp.json")
                }
            }
            if ($targets.Count -eq 0) {
                $summary += [pscustomobject]@{ Host = "Trae CN"; Status = "skipped (not installed)"; Path = "" }
                continue
            }
            foreach ($mcpPath in $targets) {
                if (Test-Path $mcpPath) {
                    Backup-IfExists $mcpPath
                    $doc = Get-Content $mcpPath -Raw -Encoding UTF8 | ConvertFrom-Json
                } else {
                    $doc = [pscustomobject]@{ mcpServers = [pscustomobject]@{} }
                }
                if (-not $doc.mcpServers) {
                    $doc | Add-Member -NotePropertyName mcpServers -NotePropertyValue ([pscustomobject]@{}) -Force
                }
                $entry = [ordered]@{
                    command = $McpExe
                    args    = @()
                    env     = $EnvMap
                }
                $doc.mcpServers | Add-Member -NotePropertyName sixthsense -NotePropertyValue ([pscustomobject]$entry) -Force
                $json = $doc | ConvertTo-Json -Depth 10
                [System.IO.File]::WriteAllText($mcpPath, $json + "`n", $Utf8NoBom)
                $summary += [pscustomobject]@{ Host = "Trae CN"; Status = "configured"; Path = $mcpPath }
            }
        }
        "dsh" {
            $patch = "$env:USERPROFILE\.dsh\profiles\desktop\cordis.patch.yml"
            if (-not (Test-Path $patch)) {
                $summary += [pscustomobject]@{ Host = "DSH"; Status = "skipped (not found)"; Path = $patch }
                continue
            }
            $raw = [System.IO.File]::ReadAllText($patch, [System.Text.Encoding]::UTF8)
            if ($raw -match 'serverName:\s*sixthsense\b') {
                $summary += [pscustomobject]@{ Host = "DSH"; Status = "already configured"; Path = $patch }
                continue
            }
            Backup-IfExists $patch
            $ollamaYaml = if ($env:OLLAMA_MODELS) { "          OLLAMA_MODELS: '$($env:OLLAMA_MODELS)'`n" } else { "" }
            $yamlBlock = @"
- insert:
    - id: mcp-sixthsense
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: sixthsense
        transport: stdio
        command: '$McpExe'
        args: []
        env:
          PYTHONUTF8: "1"
${ollamaYaml}          SIXTHSENSE_LESSONS_DB: '$($EnvMap.SIXTHSENSE_LESSONS_DB)'
          SIXTHSENSE_VISUAL_MODEL: '$($EnvMap.SIXTHSENSE_VISUAL_MODEL)'
"@
            [System.IO.File]::WriteAllText($patch, $raw.TrimEnd() + "`n" + $yamlBlock.TrimStart() + "`n", $Utf8NoBom)
            $summary += [pscustomobject]@{ Host = "DSH"; Status = "added"; Path = $patch }
        }
        "vscode" {
            $userDir = "$env:APPDATA\Code\User"
            if (-not (Test-Path $userDir)) {
                $summary += [pscustomobject]@{ Host = "VS Code"; Status = "skipped (not installed)"; Path = $userDir }
                continue
            }
            $mcpPath = Join-Path $userDir "mcp.json"
            if (Test-Path $mcpPath) {
                Backup-IfExists $mcpPath
                $doc = Get-Content $mcpPath -Raw -Encoding UTF8 | ConvertFrom-Json
            } else {
                $doc = [pscustomobject]@{ servers = [pscustomobject]@{} }
            }
            if (-not $doc.servers) {
                $doc | Add-Member -NotePropertyName servers -NotePropertyValue ([pscustomobject]@{}) -Force
            }
            $entry = [ordered]@{
                type    = "stdio"
                command = $McpExe
                args    = @()
                env     = $EnvMap
            }
            $doc.servers | Add-Member -NotePropertyName sixthsense -NotePropertyValue ([pscustomobject]$entry) -Force
            $json = $doc | ConvertTo-Json -Depth 10
            [System.IO.File]::WriteAllText($mcpPath, $json + "`n", $Utf8NoBom)
            $summary += [pscustomobject]@{ Host = "VS Code"; Status = "configured"; Path = $mcpPath }
        }
    }
}

$summary | Format-Table -AutoSize
