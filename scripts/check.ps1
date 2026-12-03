# Run every quality gate. Exits non-zero at the first failure.
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)

$steps = @(
    @('Format',     @('ruff', 'format', '--check', '.')),
    @('Lint',       @('ruff', 'check', '.')),
    @('Types',      @('mypy')),
    @('Boundaries', @('lint-imports')),
    @('Tests',      @('pytest', '--cov', '--cov-report=term-missing'))
)

foreach ($step in $steps) {
    $name, $command = $step
    Write-Host "== $name" -ForegroundColor Cyan
    uv run --locked @command
    if ($LASTEXITCODE -ne 0) {
        Write-Host "$name failed" -ForegroundColor Red
        exit $LASTEXITCODE
    }
}
Write-Host 'All checks passed' -ForegroundColor Green
