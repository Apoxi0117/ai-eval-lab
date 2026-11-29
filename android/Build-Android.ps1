param(
    [Parameter(Mandatory)] [string] $OutputDirectory,
    [Parameter(Mandatory)] [string] $JavaHome,
    [Parameter(Mandatory)] [string] $PlatformDirectory,
    [Parameter(Mandatory)] [string] $BuildToolsDirectory,
    [Parameter(Mandatory)] [string] $Keystore,
    [string] $KeyAlias = "aieval",
    [string] $Python = "python"
)

$ErrorActionPreference = "Stop"
if (-not $env:AI_EVAL_SIGNING_PASSWORD) { throw "Set AI_EVAL_SIGNING_PASSWORD for the selected keystore." }
$JavaHome = (Resolve-Path -LiteralPath $JavaHome).Path
$env:JAVA_HOME = $JavaHome
$androidJar = Join-Path (Resolve-Path -LiteralPath $PlatformDirectory).Path "android.jar"
$buildTools = (Resolve-Path -LiteralPath $BuildToolsDirectory).Path
$Keystore = (Resolve-Path -LiteralPath $Keystore).Path
$build = (New-Item -ItemType Directory -Force $OutputDirectory).FullName
$apk = Join-Path $build "AI-Eval-Lab-Android.apk"
if (Test-Path -LiteralPath $apk) { throw "Choose a clean output directory." }
$classes = (New-Item -ItemType Directory -Force (Join-Path $build "classes")).FullName
$assets = (New-Item -ItemType Directory -Force (Join-Path $build "assets/web")).FullName
$dex = (New-Item -ItemType Directory -Force (Join-Path $build "dex")).FullName

function Run($Executable, [string[]] $Arguments) {
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Build step failed: $Executable" }
}
foreach ($file in Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot "web") -File) {
    Copy-Item -LiteralPath $file.FullName -Destination $assets
}
$demo = (Resolve-Path (Join-Path $PSScriptRoot "../data/hardware_assistant_demo.jsonl")).Path
Run $Python @((Join-Path $PSScriptRoot "build-seed.py"), $demo, (Join-Path $assets "seed.js"))
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "../LICENSE") -Destination (Join-Path $build "assets/LICENSE")
$resources = Join-Path $build "resources.zip"
$baseApk = Join-Path $build "app-base.apk"
$alignedApk = Join-Path $build "app-aligned.apk"
$classesJar = Join-Path $build "classes.jar"
$aapt = Join-Path $buildTools "aapt2.exe"
Run $aapt @("compile", "--dir", (Join-Path $PSScriptRoot "res"), "-o", $resources)
Run $aapt @("link", "-I", $androidJar, "--manifest", (Join-Path $PSScriptRoot "AndroidManifest.xml"),
    "-A", (Join-Path $build "assets"), "-o", $baseApk, $resources)
$sources = @(Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot "src") -Filter "*.java" -Recurse | ForEach-Object FullName)
Run (Join-Path $JavaHome "bin/javac.exe") (@("-encoding", "UTF-8", "--release", "8", "-classpath", $androidJar, "-d", $classes) + $sources)
Run (Join-Path $JavaHome "bin/jar.exe") @("cf", $classesJar, "-C", $classes, ".")
Run (Join-Path $buildTools "d8.bat") @("--release", "--min-api", "26", "--lib", $androidJar, "--output", $dex, $classesJar)
@'
import sys
import zipfile
from pathlib import Path

with zipfile.ZipFile(sys.argv[1], "a", zipfile.ZIP_DEFLATED) as apk:
    for dex in Path(sys.argv[2]).glob("classes*.dex"):
        apk.write(dex, dex.name)
'@ | & $Python - $baseApk $dex
if ($LASTEXITCODE -ne 0) { throw "Could not package Android bytecode." }
Run (Join-Path $buildTools "zipalign.exe") @("-f", "4", $baseApk, $alignedApk)
Run (Join-Path $buildTools "apksigner.bat") @("sign", "--ks", $Keystore, "--ks-key-alias", $KeyAlias,
    "--ks-pass", "env:AI_EVAL_SIGNING_PASSWORD", "--out", $apk, $alignedApk)
Run (Join-Path $buildTools "apksigner.bat") @("verify", "--verbose", $apk)
Write-Output $apk
