#!/bin/sh
# Build the Linux release package: a gbaserv linked statically against a minimal mGBA, plus the Python files.
# Run on Ubuntu 24.04 with: gcc make cmake curl patch libpng-dev zlib1g-dev libminizip-dev libinih-dev
# Usage: tools/dist.sh VERSION      -> dist/fe-mcp-VERSION-linux-<arch>.tar.gz
set -e
version=${1:?usage: tools/dist.sh VERSION}
repo=$(cd "$(dirname "$0")/.." && pwd)
work="$repo/dist/build"
url=http://archive.ubuntu.com/ubuntu/pool/universe/m/mgba
orig=mgba_0.10.2+dfsg.orig.tar.xz
debian=mgba_0.10.2+dfsg-1.1build3.debian.tar.xz
rm -rf "$repo/dist"
mkdir -p "$work/src" "$work/obj"
cd "$work"
curl -sfO "$url/$orig"
curl -sfO "$url/$debian"
sha256sum -c - <<EOF
8cbfce12c7e2f1dc682df8aacc74e6608cf40e146c926cc978358466df22425c  $orig
d07f0ee2ccfdb3756e13fe35ad19519014a7a8dff608ef07f7c73edaf26c3e17  $debian
EOF
tar xf "$orig" -C src --strip-components=1
tar xf "$debian" -C src
(cd src && for p in $(grep -v '^#' debian/patches/series); do patch -p1 -s < "debian/patches/$p"; done)

off="M_CORE_GB USE_FFMPEG USE_SQLITE3 USE_ELF USE_LUA USE_LIBZIP USE_EDITLINE USE_DISCORD_RPC USE_EPOXY USE_JSON_C
     BUILD_QT BUILD_SDL BUILD_GL BUILD_GLES2 BUILD_GLES3 BUILD_LIBRETRO BUILD_PERF BUILD_TEST ENABLE_DEBUGGERS
     ENABLE_GDB_STUB ENABLE_SCRIPTING BUILD_SHARED"
(cd obj && cmake ../src -DCMAKE_BUILD_TYPE=Release -DBUILD_STATIC=ON -DUSE_MINIZIP=ON -DUSE_PNG=ON -DUSE_ZLIB=ON \
    $(for o in $off; do printf ' -D%s=OFF' $o; done) > cmake.log && make -j"$(nproc)" > make.log)
# the program must see the same structures as the library: build it with the library's own definitions
defines=$(sed -n 's/^C_DEFINES = //p' obj/CMakeFiles/mgba.dir/flags.make | tr ' ' '\n' | grep -v BUILD_STATIC)

name="fe-mcp-$version-linux-$(uname -m)"
out="$repo/dist/$name"
mkdir -p "$out"
eval "gcc -O2 -static -Iobj/include -Isrc/include $(echo $defines) \"$repo/gbaserv.c\" obj/libmgba.a \
    -lminizip -lpng16 -lz -linih -lm -lpthread -o \"$out/gbaserv\""
strip "$out/gbaserv"
cd "$repo"
cp -r ./*.py gbaserv.c Makefile README.md LICENSE tbl tools/install.sh "$out/"
cp "$work/src/LICENSE" "$out/LICENSE.mGBA"
cat > "$out/THIRD_PARTY.md" <<EOF
gbaserv is linked statically against mGBA 0.10.2 (MPL-2.0, LICENSE.mGBA), libpng, zlib, minizip, inih and glibc,
as packaged by Ubuntu 24.04. mGBA's source: $url/$orig and $url/$debian
tools/dist.sh in the fe-mcp repository rebuilds this package from them.
EOF
tar czf "dist/$name.tar.gz" -C dist "$name"
(cd dist && sha256sum "$name.tar.gz" > "$name.tar.gz.sha256")
rm -rf "$work"
echo "dist/$name.tar.gz"
