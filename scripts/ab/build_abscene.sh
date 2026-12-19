#!/bin/sh
# Builds abscene for AmigaOS 3.x (68020+) with the local vbcc cross compiler.
# On the Amiga instead (Stuff:DevPack/vbcc, assigns as in src/native/amiga/build-amigentd):
#   vc +aos68k -c99 -O2 -cpu=68020 -o RAM:abscene abscene.c -lamiga
set -e
cd "$(dirname "$0")"
VBCC=${VBCC:-/opt/vbcc}
NDK=${NDK:-/opt/ndk-dl/Include_H}
export VBCC
PATH="$VBCC/bin:$PATH" vc +"$VBCC/config/aos68k" -c99 -O2 -cpu=68020 -I"$NDK" \
    -o abscene abscene.c -lamiga -lauto
echo "built $(pwd)/abscene"
