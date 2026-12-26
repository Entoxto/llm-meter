param(
    [switch]$SkipSmoke,
    [string]$OutputRoot = 'dist',
    [switch]$UseBuiltBrowserHost,
    [switch]$WithoutBrowserHost
)

$ErrorActionPreference = 'Stop'
if ($WithoutBrowserHost -and $UseBuiltBrowserHost) {
    throw 'Choose either -WithoutBrowserHost or -UseBuiltBrowserHost.'
}
if ($WithoutBrowserHost -and -not $PSBoundParameters.ContainsKey('OutputRoot')) {
    $OutputRoot = 'build\staged-core'
}
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$installed = Join-Path $projectRoot 'dist\ModelStudio'
if (-not $WithoutBrowserHost -and -not $PSBoundParameters.ContainsKey('OutputRoot') -and (Test-Path -LiteralPath $installed)) {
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
$stagingRoot = if ($WithoutBrowserHost) { 'build\staged-core' } else { 'build\staged-release' }
$staged = $distRoot.TrimEnd('\') -eq (Join-Path $projectRoot $stagingRoot)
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
$browserWork = $null
try {
    $env:UV_PROJECT_ENVIRONMENT = Join-Path $projectRoot '.venv'
    & uv sync --locked --group build --check --offline
    if ($LASTEXITCODE -ne 0) {
        throw 'Run uv sync --locked --group build before packaging.'
    }
    if ($UseBuiltBrowserHost) {
        $relativeBundle = & $python -B -c 'from pathlib import Path; from model_studio.integrations.browser_host import available, bundle_root; available() and print(bundle_root().relative_to(Path.cwd()))'
        if ($LASTEXITCODE -ne 0 -or -not $relativeBundle) { throw 'No complete Studio browser host found.' }
        $browserBundle = Join-Path $projectRoot $relativeBundle
    } elseif (-not $WithoutBrowserHost) {
        # npm ci replaces node_modules. Keep both that tree and the intermediate
        # Electron package out of the developer's checkout, even on failure.
        $scratch = Join-Path $buildRoot ('browser-' + [guid]::NewGuid().ToString('N'))
        $browserWork = (New-Item -ItemType Directory -Path $scratch).FullName
        Get-ChildItem -LiteralPath (Join-Path $projectRoot 'browser-host') |
            Where-Object { $_.Name -notin 'node_modules', 'dist' } |
            Copy-Item -Destination $browserWork -Recurse
        & npm.cmd --prefix $browserWork ci --ignore-scripts
        if ($LASTEXITCODE -ne 0) { throw 'Browser host dependency installation failed.' }
        & npm.cmd --prefix $browserWork run package:win
        if ($LASTEXITCODE -ne 0) { throw 'Browser host build failed.' }
        $browserBundle = Join-Path $browserWork 'dist\win-unpacked'
    }
    if (-not $WithoutBrowserHost -and -not (Test-Path -LiteralPath (Join-Path $browserBundle 'ModelStudioBrowser.exe') -PathType Leaf)) {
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
    $companion = Join-Path $distTarget 'browser-host'
    if ($WithoutBrowserHost) {
        if (Test-Path -LiteralPath $companion) { throw 'Unexpected browser host in core build.' }
    } elseif ($UseBuiltBrowserHost) {
        Copy-Item -LiteralPath $browserBundle -Destination $companion -Recurse
    } else {
        [IO.Directory]::Move($browserBundle, $companion)
    }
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
    Remove-Item -LiteralPath $analysisTarget -Recurse -Force
    Write-Host "Build ready: $exe"
}
finally {
    $env:UV_PROJECT_ENVIRONMENT = $previousUVEnvironment
    $env:PATH = $previousPath
    $env:PYTHONPATH = $previousPythonPath
    $env:QT_PLUGIN_PATH = $previousQtPluginPath
    $env:QML_IMPORT_PATH = $previousQmlImportPath
    Pop-Location
    if ($browserWork) {
        Remove-Item -LiteralPath $browserWork -Recurse -Force
    }
}
