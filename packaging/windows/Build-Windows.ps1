param(
    [Parameter(Mandatory)] [string] $OutputDirectory,
    [string] $BuilderPython = "python",
    [string] $RuntimeArchive
)

$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path
$output = (New-Item -ItemType Directory -Force $OutputDirectory).FullName
$bundle = Join-Path $output "AI-Eval-Lab-Windows-x64"
$zip = "$bundle.zip"
if ((Test-Path -LiteralPath $bundle) -or (Test-Path -LiteralPath $zip)) {
    throw "Choose a clean output directory."
}
$runtime = New-Item -ItemType Directory -Path (Join-Path $bundle "runtime") -Force
$app = New-Item -ItemType Directory -Path (Join-Path $bundle "app") -Force
if (-not $RuntimeArchive) {
    $RuntimeArchive = Join-Path $output "python-3.13.12-embed-amd64.zip"
    Invoke-WebRequest "https://www.python.org/ftp/python/3.13.12/python-3.13.12-embed-amd64.zip" -OutFile $RuntimeArchive
}
Expand-Archive -LiteralPath $RuntimeArchive -DestinationPath $runtime.FullName
@(
    "python313.zip"
    "."
    "..\app"
    "Lib\site-packages"
    "import site"
) | Set-Content -LiteralPath (Join-Path $runtime.FullName "python313._pth") -Encoding ascii

$python = Join-Path $runtime.FullName "python.exe"
$packages = Join-Path $runtime.FullName "Lib/site-packages"
& $BuilderPython -m pip --python $python install --only-binary=:all: --no-compile --disable-pip-version-check `
    --target $packages -r (Join-Path $repo "requirements.txt") -r (Join-Path $PSScriptRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed. The build interpreter needs pip 22.3 or above." }

$files = @(
    "app.py", "api_runner.py", "device_simulator.py", "evaluation.py", "lab_pages.py",
    "release_report.py", "run_history.py", "sidebar.py", "analysis_metrics.py", "judge.py",
    "example_sets.py", "tool_eval.py", "LICENSE", "requirements.txt", ".streamlit/config.toml",
    ".streamlit/sidebar.css", "data/hardware_assistant_demo.jsonl", "data/smart_home_questions.jsonl",
    "data/hardware_instruction_questions.jsonl", "data/agent_tool_questions.jsonl",
    "assets/ai-eval-lab.png", "assets/ai-eval-lab.ico"
)
foreach ($file in $files) {
    $destination = Join-Path $app.FullName $file
    New-Item -ItemType Directory -Force (Split-Path -Parent $destination) | Out-Null
    Copy-Item -LiteralPath (Join-Path $repo $file) -Destination $destination
}
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "windows_launcher.py") -Destination $app.FullName
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "desktop_window.py") -Destination $app.FullName
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "Start-AI-Eval-Lab.cmd") -Destination $bundle
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "Start-Here.txt") -Destination $bundle
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "THIRD-PARTY-NOTICES.txt") -Destination $bundle
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "Third-Party-Licenses") -Destination $bundle -Recurse
$compiler = Join-Path $env:WINDIR "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) { throw "The Windows .NET Framework C# compiler is required." }
& $compiler /nologo /target:winexe /platform:x64 /codepage:65001 /r:System.Windows.Forms.dll `
    "/win32icon:$(Join-Path $app.FullName 'assets/ai-eval-lab.ico')" `
    "/out:$(Join-Path $bundle 'AI Eval Lab.exe')" (Join-Path $PSScriptRoot "AIEvalLab.cs")
if ($LASTEXITCODE -ne 0) { throw "Could not build the Windows launcher." }
& $python -B -c "from PySide6.QtWebEngineWidgets import QWebEngineView; import streamlit; print(streamlit.__version__)"
if ($LASTEXITCODE -ne 0) { throw "Bundled Python could not load the workbench and desktop renderer." }

@'
import sys
import zipfile
from pathlib import Path

bundle = Path(sys.argv[1])
with zipfile.ZipFile(sys.argv[2], "w", zipfile.ZIP_DEFLATED, compresslevel=5) as archive:
    for path in sorted(bundle.rglob("*")):
        relative = path.relative_to(bundle)
        if path.is_file() and path.name != "direct_url.json" and "__pycache__" not in relative.parts and relative.parts[:4] != (
            "runtime", "Lib", "site-packages", "bin"
        ):
            archive.write(path, Path(bundle.name) / relative)
'@ | & $BuilderPython - $bundle $zip
if ($LASTEXITCODE -ne 0) { throw "Could not write the portable ZIP." }
Write-Output $zip
