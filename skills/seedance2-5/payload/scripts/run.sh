#!/bin/sh
# One supported text wrapper; initialization and business behavior stay in bootstrap.py.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
if [ -n "${QINGHUI_BOOTSTRAP_PYTHON:-}" ]; then
    exec "$QINGHUI_BOOTSTRAP_PYTHON" "$root/scripts/bootstrap.py" "$@"
fi
# 同用户共享缓存优先；包目录没有 .venv 是正常状态，不据此重新安装。
shared=${QINGHUI_SHARED_RUNTIME_DIR:-"$HOME/.qinghui/workbuddy/runtimes"}
case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*)
        if command -v cygpath >/dev/null 2>&1; then shared=$(cygpath -u "$shared"); fi
        ;;
esac
for candidate in "$shared"/*/*/.venv/Scripts/pythonw.exe "$shared"/*/*/.venv/Scripts/python.exe "$shared"/*/*/.venv/bin/python python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
        exec "$candidate" "$root/scripts/bootstrap.py" "$@"
    fi
done
runtime="$root/.runtime"
export UV_CACHE_DIR="$shared/bootstrap/cache"
export UV_PYTHON_INSTALL_DIR="$shared/bootstrap/python"
export UV_HTTP_TIMEOUT=20 UV_HTTP_RETRIES=0
if command -v uv >/dev/null 2>&1; then
    exec uv run --no-project --python 3.11 "$root/scripts/bootstrap.py" "$@"
fi
mkdir -p "$runtime"
case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*)
        tool="$runtime/uv.exe"
        if [ ! -f "$tool" ]; then
            if ! command -v powershell.exe >/dev/null 2>&1 || ! command -v cygpath >/dev/null 2>&1; then
                printf '%s\n' '{"status":"failed","errorCode":"WB_ENVIRONMENT_PREPARE_FAILED","errorMessage":"No usable Python, uv or native bootstrap tools were found"}'
                exit 1
            fi
            QINGHUI_LAUNCH_ROOT=$(cygpath -w "$root")
            export QINGHUI_LAUNCH_ROOT
            powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -Command '
$ErrorActionPreference="Stop"
$r=$env:QINGHUI_LAUNCH_ROOT
$d=Join-Path $r ".runtime"
$u=Join-Path $d "uv.exe"
New-Item -ItemType Directory -Path $d -Force | Out-Null
$m=Get-Content -LiteralPath (Join-Path $r "scripts/bootstrap-runtime.json") -Raw -Encoding UTF8 | ConvertFrom-Json
$a=if($env:PROCESSOR_ARCHITECTURE -eq "ARM64" -or $env:PROCESSOR_ARCHITEW6432 -eq "ARM64"){$m.win_arm64}else{$m.win_amd64}
$p=Join-Path $d "uv.download"
Invoke-WebRequest -UseBasicParsing -Uri $a.url -OutFile $p -TimeoutSec 60
if((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $a.sha256){throw "Runtime checksum failed"}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$z=[IO.Compression.ZipFile]::OpenRead($p)
try{
    $e=@($z.Entries | Where-Object { $_.Name -eq "uv.exe" -and $_.Length -gt 0 })
    if($e.Count -ne 1){throw "Invalid runtime archive"}
    [IO.Compression.ZipFileExtensions]::ExtractToFile($e[0],$u,$true)
}finally{$z.Dispose()}
Remove-Item -LiteralPath $p
'
        fi
        exec "$tool" run --no-project --python 3.11 "$root/scripts/bootstrap.py" "$@"
        ;;
esac
if [ ! -x "$runtime/uv" ]; then
    case "$(uname -s):$(uname -m)" in
        Darwin:arm64) key=darwin_arm64 ;;
        Darwin:x86_64) key=darwin_amd64 ;;
        *) printf '%s\n' '{"status":"failed","errorCode":"WB_ENVIRONMENT_PREPARE_FAILED","errorMessage":"No compatible Python or uv runtime was found"}'; exit 1 ;;
    esac
    manifest="$root/scripts/bootstrap-runtime.json"
    url=$(/usr/bin/plutil -extract "$key.url" raw -o - "$manifest")
    expected=$(/usr/bin/plutil -extract "$key.sha256" raw -o - "$manifest")
    package=$(mktemp "$runtime/uv-download.XXXXXX")
    trap 'rm -f "$package"' EXIT HUP INT TERM
    /usr/bin/curl --fail --silent --show-error --location --max-time 60 "$url" -o "$package"
    actual=$(/usr/bin/shasum -a 256 "$package" | /usr/bin/cut -d ' ' -f 1)
    [ "$actual" = "$expected" ] || { printf '%s\n' 'Runtime checksum failed' >&2; exit 1; }
    /usr/bin/unzip -p "$package" '*/uv' > "$runtime/uv"
    chmod 700 "$runtime/uv"
    rm -f "$package"
    trap - EXIT HUP INT TERM
fi
exec "$runtime/uv" run --no-project --python 3.11 "$root/scripts/bootstrap.py" "$@"
