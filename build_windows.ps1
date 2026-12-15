param(
    [switch]$NoPause
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$LogFile = Join-Path $Root "build_windows.log"
$ExitCode = 0
$TranscriptStarted = $false

function Invoke-Checked {
    param(
        [Parameter(Mandatory = $true)][string]$Label,
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $false)][string[]]$Arguments = @()
    )

    Write-Host "==> $Label"
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $FilePath @Arguments
        $rc = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevPref
    }
    if ($null -ne $rc -and $rc -ne 0) {
        throw "$Label failed with exit code $rc"
    }
}

function Find-PythonHost {
    $candidates = @(
        @{ Cmd = "py"; Args = @("-3.12") },
        @{ Cmd = "py"; Args = @("-3.11") },
        @{ Cmd = "py"; Args = @("-3.10") },
        @{ Cmd = "python"; Args = @() },
        @{ Cmd = "py"; Args = @("-3") }
    )

    foreach ($cand in $candidates) {
        $cmdInfo = Get-Command $cand.Cmd -ErrorAction SilentlyContinue
        if (-not $cmdInfo) {
            continue
        }
        $prevPref = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $probeArgs = $cand.Args + @("-c", "import sys; print(sys.executable)")
            $out = & $cand.Cmd @probeArgs 2>$null
            $rc = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prevPref
        }
        if ($rc -ne 0 -or -not $out) {
            continue
        }
        $exePath = ($out | Select-Object -First 1).ToString().Trim()
        if (-not $exePath -or ($exePath -match "WindowsApps") -or (-not (Test-Path $exePath))) {
            continue
        }
        return @{
            Cmd = $cand.Cmd
            Args = $cand.Args
            Executable = $exePath
        }
    }
    return $null
}

function Find-TesseractDir {
    $candidates = New-Object System.Collections.Generic.List[string]
    if ($env:TESSERACT_DIR) {
        $candidates.Add($env:TESSERACT_DIR)
    }
    $candidates.Add((Join-Path $Root "tesseract-win"))
    $candidates.Add("C:\Program Files\Tesseract-OCR")
    $candidates.Add("C:\Program Files (x86)\Tesseract-OCR")
    if ($env:LOCALAPPDATA) {
        $candidates.Add((Join-Path $env:LOCALAPPDATA "Programs\Tesseract-OCR"))
    }

    $cmd = Get-Command tesseract.exe -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source) {
        $candidates.Add((Split-Path -Parent $cmd.Source))
    }

    foreach ($regPath in @(
        "HKLM:\SOFTWARE\Tesseract-OCR",
        "HKLM:\SOFTWARE\WOW6432Node\Tesseract-OCR",
        "HKCU:\SOFTWARE\Tesseract-OCR"
    )) {
        if (Test-Path $regPath) {
            try {
                $props = Get-ItemProperty -Path $regPath -ErrorAction SilentlyContinue
                foreach ($propName in @("InstallDir", "Path", "(default)")) {
                    $val = $props.$propName
                    if ($val) {
                        $candidates.Add($val.ToString())
                    }
                }
            } catch {
            }
        }
    }

    foreach ($dir in $candidates) {
        if (-not $dir) {
            continue
        }
        $exe = Join-Path $dir "tesseract.exe"
        if (Test-Path $exe) {
            return $dir
        }
    }
    return $null
}

try {
    try {
        Start-Transcript -Path $LogFile -Force | Out-Null
        $TranscriptStarted = $true
    } catch {
        Write-Warning "Could not start transcript at ${LogFile}: $($_.Exception.Message)"
    }

    Write-Host "==> Build root: $Root"
    Write-Host "==> Log file:   $LogFile"

    $LocalBase = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } elseif ($env:TEMP) { $env:TEMP } else { $Root }
    $BuildBase = Join-Path $LocalBase "screen-translate-win-build"
    $VenvDir = Join-Path $BuildBase "venv"
    $WorkDir = Join-Path $BuildBase "work"
    $StageDistDir = Join-Path $BuildBase "dist"
    $StageApp = Join-Path $StageDistDir "ScreenTranslate"
    $StageZip = Join-Path $BuildBase "screen-translate-windows-x86_64.zip"

    New-Item -ItemType Directory -Force -Path $BuildBase | Out-Null
    Write-Host "==> Staging build on local Windows disk: $BuildBase"

    $Py = Join-Path $VenvDir "Scripts\python.exe"
    $PyInstaller = Join-Path $VenvDir "Scripts\pyinstaller.exe"

    if (Get-Command uv -ErrorAction SilentlyContinue) {
        Invoke-Checked "Creating Python 3.12 build environment via uv" "uv" @("venv", "--python", "3.12", $VenvDir, "--clear")
        Invoke-Checked "Installing build dependencies via uv" "uv" @("pip", "install", "--python", $Py, "PyQt6", "Pillow", "requests", "ctranslate2", "sentencepiece", "pyinstaller")
    } else {
        $hostPy = Find-PythonHost
        if ($null -eq $hostPy) {
            throw "Python 3.10+ not found (and uv is not installed). Install Python 3.12 from python.org or install uv first."
        }
        Write-Host "==> Using host Python: $($hostPy.Executable)"

        $venvValid = $false
        if (Test-Path $Py) {
            $prevPref = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
                & $Py -c "import sys" 2>$null
                if ($LASTEXITCODE -eq 0) {
                    $venvValid = $true
                }
            } finally {
                $ErrorActionPreference = $prevPref
            }
        }

        if ($venvValid) {
            Write-Host "==> Reusing existing build venv: $VenvDir"
        } else {
            if (Test-Path $VenvDir) {
                Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $VenvDir
            }
            Invoke-Checked "Creating build venv via Python" $hostPy.Cmd ($hostPy.Args + @("-m", "venv", $VenvDir))
        }

        Invoke-Checked "Upgrading pip in build venv" $Py @("-m", "pip", "install", "--upgrade", "pip")
        Invoke-Checked "Installing build dependencies via pip" $Py @("-m", "pip", "install", "PyQt6", "Pillow", "requests", "ctranslate2", "sentencepiece", "pyinstaller")
    }

    Invoke-Checked "Fetching popular Tesseract OCR packs (eng, vie, chi_sim, chi_tra, jpn, kor, fra, deu, spa, rus)" $Py @((Join-Path $Root "packaging\fetch_tessdata.py"))
    Invoke-Checked "Fetching multilingual offline NLLB-200 translation model (CTranslate2 INT8)" $Py @((Join-Path $Root "packaging\fetch_local_model.py"))
    Invoke-Checked "Generating Windows .ico icon" $Py @((Join-Path $Root "packaging\make_ico.py"), (Join-Path $Root "packaging\screen-translate.ico"))

    $TessDir = Find-TesseractDir
    if (-not $TessDir -and (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Host "==> Tesseract-OCR not found. Trying winget install UB-Mannheim.TesseractOCR..."
        $prevPref = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & winget install --id UB-Mannheim.TesseractOCR -e --accept-source-agreements --accept-package-agreements
        } catch {
            Write-Warning "winget install Tesseract-OCR failed: $($_.Exception.Message)"
        } finally {
            $ErrorActionPreference = $prevPref
        }
        $TessDir = Find-TesseractDir
    }

    if ($TessDir) {
        $env:TESSERACT_DIR = $TessDir
        Write-Host "==> Bundling Tesseract from: $TessDir"
    } else {
        Write-Warning "[WARN] Tesseract-OCR not found. Install UB-Mannheim.TesseractOCR or set TESSERACT_DIR to bundle OCR offline."
    }

    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $WorkDir, $StageDistDir, $StageZip

    Invoke-Checked "Building standalone Windows bundle via PyInstaller" $PyInstaller @(
        "--noconfirm",
        "--clean",
        "--workpath", $WorkDir,
        "--distpath", $StageDistDir,
        (Join-Path $Root "packaging\screen-translate.spec")
    )

    Write-Host "==> Verifying staged build artifacts..."
    $ExePath = Join-Path $StageApp "ScreenTranslate.exe"
    $InternalDir = Join-Path $StageApp "_internal"
    $PyDll = Get-ChildItem -Path $InternalDir -Filter "python3*.dll" -ErrorAction SilentlyContinue | Select-Object -First 1
    $ModelBin = Join-Path $InternalDir "models\nllb-200-distilled-600M-ct2-int8\model.bin"
    $EngTess = Join-Path $InternalDir "tessdata\eng.traineddata"

    if (-not (Test-Path $ExePath)) {
        throw "Verification failed: missing $ExePath"
    }
    if (-not (Test-Path $InternalDir)) {
        throw "Verification failed: missing $InternalDir"
    }
    if ($null -eq $PyDll) {
        throw "Verification failed: missing python3*.dll inside $InternalDir"
    }
    if (-not (Test-Path $ModelBin)) {
        throw "Verification failed: missing bundled translation model at $ModelBin"
    }
    if (-not (Test-Path $EngTess)) {
        throw "Verification failed: missing bundled tessdata at $EngTess"
    }

    $BundledTess = Join-Path $InternalDir "tesseract\tesseract.exe"
    if (Test-Path $BundledTess) {
        Write-Host "[OK] Bundled Tesseract: $BundledTess"
        Invoke-Checked "Smoke test 2: Bundled Tesseract OCR (--version)" $BundledTess @("--version")
    } else {
        Write-Warning "[WARN] tesseract.exe was NOT bundled into _internal\tesseract\ (OCR will depend on system Tesseract-OCR)."
    }

    Write-Host "==> Smoke test 1: Offline local translation (NLLB-200 + sentencepiece + ctranslate2)..."
    $SmokeOut = Join-Path $BuildBase "smoke_translate.out.txt"
    $SmokeErr = Join-Path $BuildBase "smoke_translate.err.txt"
    Remove-Item -Force -ErrorAction SilentlyContinue $SmokeOut, $SmokeErr
    $proc = Start-Process -FilePath $ExePath `
        -ArgumentList '--test-translate "Hello world" --engine local --source English --target Vietnamese' `
        -WorkingDirectory $StageApp `
        -NoNewWindow `
        -Wait `
        -PassThru `
        -RedirectStandardOutput $SmokeOut `
        -RedirectStandardError $SmokeErr
    $outText = if (Test-Path $SmokeOut) { Get-Content -Path $SmokeOut -Raw -Encoding UTF8 -ErrorAction SilentlyContinue } else { "" }
    $errText = if (Test-Path $SmokeErr) { Get-Content -Path $SmokeErr -Raw -Encoding UTF8 -ErrorAction SilentlyContinue } else { "" }
    if ($outText) {
        Write-Host "  Smoke stdout: $($outText.Trim())"
    }
    if ($errText) {
        Write-Host "  Smoke stderr: $($errText.Trim())"
    }
    if ($proc.ExitCode -ne 0 -or [string]::IsNullOrWhiteSpace($outText)) {
        throw "Offline translation smoke test failed (exit code $($proc.ExitCode))."
    }
    Write-Host "[OK] Offline translation smoke test passed."

    $FinalRoot = Join-Path $Root "dist"
    $FinalApp = Join-Path $FinalRoot "windows\ScreenTranslate"
    $FinalZip = Join-Path $FinalRoot "screen-translate-windows-x86_64.zip"

    New-Item -ItemType Directory -Force -Path $FinalApp | Out-Null

    Write-Host "==> Exporting standalone folder to: $FinalApp"
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & robocopy $StageApp $FinalApp /MIR /R:2 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
        $roboRc = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevPref
    }
    if ($roboRc -ge 8) {
        throw "robocopy failed with exit code $roboRc while exporting to $FinalApp"
    }

    Invoke-Checked "Creating Zip64 archive" $Py @((Join-Path $Root "packaging\make_zip.py"), $StageApp, $StageZip)
    New-Item -ItemType Directory -Force -Path $FinalRoot | Out-Null
    Copy-Item -Path $StageZip -Destination $FinalZip -Force

    $FinalExe = Join-Path $FinalApp "ScreenTranslate.exe"
    if (-not (Test-Path $FinalExe)) {
        throw "Export failed: missing $FinalExe"
    }
    if (-not (Test-Path $FinalZip)) {
        throw "Export failed: missing $FinalZip"
    }

    Write-Host ""
    Write-Host "Windows build finished!"
    Write-Host "- Executable: $FinalExe"
    Write-Host "- Archive:    $FinalZip"
    Write-Host "- Build log:  $LogFile"
    Write-Host "Note: Always run ScreenTranslate.exe inside dist\windows\ScreenTranslate\ (never run files from build\)."
} catch {
    $ExitCode = 1
    Write-Host ""
    Write-Host "[ERROR] $($_.Exception.Message)" -ForegroundColor Red
    if ($_.ScriptStackTrace) {
        Write-Host $_.ScriptStackTrace -ForegroundColor DarkRed
    }
    Write-Host "Log saved at: $LogFile" -ForegroundColor Yellow
} finally {
    if ($TranscriptStarted) {
        try {
            Stop-Transcript | Out-Null
        } catch {
        }
    }
    if (-not $NoPause -and [string]::IsNullOrEmpty($env:CI) -and [string]::IsNullOrEmpty($env:GITHUB_ACTIONS)) {
        try {
            Read-Host "Press Enter to exit" | Out-Null
        } catch {
        }
    }
    exit $ExitCode
}
