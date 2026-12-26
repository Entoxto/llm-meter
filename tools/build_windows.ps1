param(
    [switch]$SkipSmoke,
    [string]$OutputRoot = 'dist',
    [switch]$UseBuiltBrowserHost
)

$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$installed = Join-Path $projectRoot 'dist\ModelStudio'
if (-not $PSBoundParameters.ContainsKey('OutputRoot') -and (Test-Path -LiteralPath $installed)) {
    $OutputRoot = 'build\staged-release'
    Write-Host "Keeping the installed copy. Rebuilding in $OutputRoot."
}
$distRoot = [IO.Path]::GetFullPath((Join-Path $projectRoot $OutputRoot))
$distTarget = [IO.Path]::GetFullPath((Join-Path $distRoot 'ModelStudio'))
$buildRoot = [IO.Path]::GetFullPath((Join-Path $projectRoot 'build\pyinstaller'))
$analysisTarget = [IO.Path]::GetFullPath((Join-Path $buildRoot 'ModelStudio'))
$specRoot = [IO.Path]::GetFullPath((Join-Path $projectRoot 'packaging'))
$projectPrefix = $projectRoot.TrimEnd('\') + '\'

if (-not $distTarget.StartsWith($projectPrefix, [StringComparison]::OrdinalIgnoreCase) -or
    -not $buildRoot.StartsWith($projectPrefix, [StringComparison]::OrdinalIgnoreCase) -or
    -not $analysisTarget.StartsWith($projectPrefix, [StringComparison]::OrdinalIgnoreCase) -or
    -not $specRoot.StartsWith($projectPrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Build paths escaped the project directory.'
}
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'Run uv sync --locked --group build before packaging.'
}

# Reuse only a known, unchanged staging output. An installation or an unknown
# folder (including an interrupted build) must always survive a rebuild.
$staged = $distTarget -eq (Join-Path $projectRoot 'build\staged-release\ModelStudio')
$manifest = Join-Path $distRoot '.modelstudio.sha256'
function Get-BundleInventory([string]$Directory) {
    foreach ($item in Get-ChildItem -LiteralPath $Directory -Force | Sort-Object Name) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Unexpected link in bundle: $($item.FullName)"
        }
        if ($item.PSIsContainer) {
            Get-BundleInventory $item.FullName
        } else {
            (Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256).Hash + '  ' +
                $item.FullName.Substring($distTarget.Length + 1)
        }
    }
}
foreach ($target in @($distTarget, $analysisTarget)) {
    for ($path = $target; $path -ne $projectRoot; $path = Split-Path -Parent $path) {
        if ((Test-Path -LiteralPath $path) -and
            ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Unexpected link in build path: $path"
        }
    }
}
if ($staged -and (Test-Path -LiteralPath $manifest) -and
    ((Get-Item -LiteralPath $manifest -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw 'Unexpected link in staging manifest.'
}
if ((Test-Path -LiteralPath $distTarget) -and
    (-not $staged -or -not (Test-Path -LiteralPath $manifest -PathType Leaf))) {
    throw "Refusing to overwrite an existing installation or unverified bundle: $distTarget"
}

Push-Location $projectRoot
$previousUVEnvironment = $env:UV_PROJECT_ENVIRONMENT
$previousPath = $env:PATH
$previousPythonPath = $env:PYTHONPATH
$previousQtPluginPath = $env:QT_PLUGIN_PATH
$previousQmlImportPath = $env:QML_IMPORT_PATH
try {
    $env:UV_PROJECT_ENVIRONMENT = Join-Path $projectRoot '.venv'
    & uv sync --locked --group build --check --offline
    if ($LASTEXITCODE -ne 0) {
        throw 'Run uv sync --locked --group build before packaging.'
    }
    $browserRoot = Join-Path $projectRoot 'browser-host'
    $browserBundle = Join-Path $browserRoot 'dist\win-unpacked'
    if (-not $UseBuiltBrowserHost) {
        & npm.cmd --prefix $browserRoot ci --ignore-scripts
        if ($LASTEXITCODE -ne 0) { throw 'Browser host dependency installation failed.' }
        & npm.cmd --prefix $browserRoot run package:win
        if ($LASTEXITCODE -ne 0) { throw 'Browser host build failed.' }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $browserBundle 'ModelStudioBrowser.exe') -PathType Leaf)) {
        throw 'Browser host bundle missing. Build browser-host before packaging Studio.'
    }
    $pythonBase = (& $python -c 'import sys; print(sys.base_prefix)').Trim()
    # Desktop hosts may prepend unrelated native DLLs to PATH. PyInstaller
    # otherwise bundles those in preference to the matching Windows/Qt DLLs.
    $env:PATH = @((Join-Path $projectRoot '.venv\Scripts'), $pythonBase,
                  (Join-Path $pythonBase 'Scripts'), (Join-Path $env:WINDIR 'System32'),
                  $env:WINDIR) -join ';'
    $env:PYTHONPATH = $null
    $env:QT_PLUGIN_PATH = $null
    $env:QML_IMPORT_PATH = $null
    if (Test-Path -LiteralPath $distTarget) {
        if (-not $staged -or
            (Compare-Object -CaseSensitive @(Get-Content -LiteralPath $manifest -Encoding UTF8) @(Get-BundleInventory $distTarget))) {
            throw "Staged bundle has changed. Inspect it before rebuilding: $distTarget"
        }
        Remove-Item -LiteralPath $distTarget -Recurse -Force
    }
    if (Test-Path -LiteralPath $analysisTarget) {
        Remove-Item -LiteralPath $analysisTarget -Recurse -Force
    }
    $arguments = @(
        '-m', 'PyInstaller', '--noconfirm',
        '--distpath', $distRoot, '--workpath', $buildRoot,
        (Join-Path $specRoot 'ModelStudio.spec')
    )
    & $python @arguments
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE."
    }
    $exe = Join-Path $distTarget 'ModelStudio.exe'
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {
        throw "Missing output: $exe"
    }
    Copy-Item -LiteralPath $browserBundle -Destination (Join-Path $distTarget 'browser-host') -Recurse
    if (-not $SkipSmoke) {
        $smokeRoot = Join-Path $buildRoot ('smoke-' + [guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Force -Path $smokeRoot | Out-Null
        $capture = Join-Path $smokeRoot 'capture.png'
        $previousQpa = $env:QT_QPA_PLATFORM
        $previousBackend = $env:QT_QUICK_BACKEND
        try {
            $env:QT_QPA_PLATFORM = 'offscreen'
            $env:QT_QUICK_BACKEND = 'software'
            $smokeArgs = @('--data-dir', ('"' + (Join-Path $smokeRoot 'data') + '"'),
                           '--capture', ('"' + $capture + '"'), '--demo', '--page', '0')
            $process = Start-Process -FilePath $exe -ArgumentList $smokeArgs -PassThru `
                -WorkingDirectory $smokeRoot -WindowStyle Hidden
            if (-not $process.WaitForExit(30000)) {
                $process.Kill()
                throw 'Packaged smoke launch did not exit within 30 seconds.'
            }
            if ($process.ExitCode -ne 0) {
                throw "Packaged smoke launch failed with exit code $($process.ExitCode)."
            }
        }
        finally {
            $env:QT_QPA_PLATFORM = $previousQpa
            $env:QT_QUICK_BACKEND = $previousBackend
        }
        if (-not (Test-Path -LiteralPath $capture -PathType Leaf) -or
            (Get-Item -LiteralPath $capture).Length -lt 1000) {
            throw "Packaged smoke capture missing or empty: $capture"
        }
        # Retain evidence on failure only. This folder was created for this invocation.
        Remove-Item -LiteralPath $smokeRoot -Recurse -Force
        Write-Host 'Packaged smoke capture passed.'
    }
    if ($staged) {
        Get-BundleInventory $distTarget | Set-Content -LiteralPath $manifest -Encoding UTF8
    }
    Write-Host "Build ready: $exe"
}
finally {
    $env:UV_PROJECT_ENVIRONMENT = $previousUVEnvironment
    $env:PATH = $previousPath
    $env:PYTHONPATH = $previousPythonPath
    $env:QT_PLUGIN_PATH = $previousQtPluginPath
    $env:QML_IMPORT_PATH = $previousQmlImportPath
    Pop-Location
}
