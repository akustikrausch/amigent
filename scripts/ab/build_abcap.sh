#!/bin/sh
# Builds abcap.exe with the C# compiler of .NET Framework 4 (part of Windows).
set -e
cd "$(dirname "$0")"
CSC=${CSC:-/mnt/c/Windows/Microsoft.NET/Framework64/v4.0.30319/csc.exe}
"$CSC" /nologo /optimize+ /platform:x64 /target:exe /out:"$(wslpath -w abcap.exe)" \
    /r:System.Drawing.dll /r:System.Windows.Forms.dll "$(wslpath -w abcap.cs)"
echo "built $(pwd)/abcap.exe"
