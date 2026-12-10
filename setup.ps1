$ErrorActionPreference = 'Stop'
$installer = Join-Path $PSScriptRoot 'tools/install.py'
if ($env:AGENT_SKILLS_PYTHON) {
    & $env:AGENT_SKILLS_PYTHON $installer @args
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    py -3 $installer @args
} elseif (Get-Command python3 -ErrorAction SilentlyContinue) {
    python3 $installer @args
} else {
    python $installer @args
}
exit $LASTEXITCODE
