# AI Eval Lab 打包说明

Windows ZIP 和 Android APK 由同一仓库构建。打包输出目录请选在源码之外。评测数据、API Key 和 Android 签名私钥应各自保存在本地。

## Windows 便携版

准备 Windows x64、PowerShell、Windows 自带的 .NET Framework C# 编译器和支持 `pip --python` 的构建用 Python（pip 22.3 或更新）。构建脚本下载 Python 3.13.12 可嵌入运行时，并打包评测依赖与 Qt WebEngine。

```powershell
.\packaging\windows\Build-Windows.ps1 -OutputDirectory C:\Build\ai-eval-lab\windows
```

在输出目录取得 `AI-Eval-Lab-Windows-x64.zip`。完整解压后双击 `AI Eval Lab.exe`。发布前请检查独立窗口、内置演示、文件上传、报告另存为和关闭窗口后本地服务退出。`Start-AI-Eval-Lab.cmd` 支持 `--no-browser` 与 `--port`，可用于服务验收。

## Android APK

准备 JDK 17、Android SDK Platform 35、Build Tools 35.0.0、Python 3 和独立的发布签名密钥。将签名库密码在本机设置为环境变量 `AI_EVAL_SIGNING_PASSWORD`，并保管好签名密钥，以便后续版本原地升级。

```powershell
.\android\Build-Android.ps1 `
  -OutputDirectory C:\Build\ai-eval-lab\android `
  -JavaHome C:\Build\jdk-17 `
  -PlatformDirectory C:\Android\platforms\android-35 `
  -BuildToolsDirectory C:\Android\build-tools\35.0.0 `
  -Keystore C:\Private\ai-eval-lab.p12
node --test android/tests/core.test.js
```

脚本输出签名的 `AI-Eval-Lab-Android.apk`，并调用 Android SDK 的 `apksigner` 验证签名。演示题目和 Unicode 大小写映射在构建时打包。
