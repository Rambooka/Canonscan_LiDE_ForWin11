#!/bin/bash
# Builds SANE's scanimage with only the backends listed in BACKENDS below
# (plustek = LiDE 20/25/30, canon_lide70 = LiDE 70/600, genesys = LiDE 35 to 220
# and 700F; see scanner_models.py), statically linked in,
# from sane-backends 1.4.0 (two small fixes to one driver, see below) and unmodified
# libusb 1.0.27 sources.
# Usage: build.sh [clean]
set -e
cd /home/build
# pixma (LiDE 300/400) is left out: it needs libjpeg, which this Cygwin lacks,
# and Canon still ships Windows drivers for those two.
BACKENDS="plustek canon_lide70 genesys"
SRC="/cygdrive/d/Projects/CanoScan LiDE 20/_build/dl/sane-backends-1.4.0.tar.gz"
DL="/cygdrive/d/Projects/CanoScan LiDE 20/_build/dl"

# libusb: Cygwin only packages 1.0.21 (2016). Build the current release
# ourselves, as a static library, and link SANE against that instead.
if [ ! -f /opt/libusb/lib/libusb-1.0.a ]; then
  rm -rf libusb-1.0.27 && tar xjf "$DL/libusb-1.0.27.tar.bz2"
  ( cd libusb-1.0.27 &&
    ./configure --prefix=/opt/libusb --disable-shared --enable-static \
      > /home/build/libusb-configure.log 2>&1 &&
    make -j8 > /home/build/libusb-make.log 2>&1 &&
    make install >> /home/build/libusb-make.log 2>&1 ) || {
      tail -30 /home/build/libusb-configure.log /home/build/libusb-make.log; exit 1; }
  echo LIBUSB OK
fi
export PKG_CONFIG_PATH=/opt/libusb/lib/pkgconfig
echo "libusb for SANE: $(pkg-config --modversion libusb-1.0)"

[ "$1" = clean ] && rm -rf sane-backends-1.4.0
[ -d sane-backends-1.4.0 ] || tar xzf "$SRC"
cd sane-backends-1.4.0
# The only changes to the SANE source: two small fixes to the LiDE 70 driver
# (accurate short waits, a working cancel). See _build/patches/apply.sh.
/bin/bash "/cygdrive/d/Projects/CanoScan LiDE 20/_build/patches/apply.sh"
# Old C in sanei_scsi.c trips errors that newer GCC enables by default.
RELAX="-Wno-error=int-conversion -Wno-error=incompatible-pointer-types -Wno-error=implicit-function-declaration"
# Configure again when the backend list changed since the last build.
[ "$(cat .backends 2>/dev/null)" = "$BACKENDS" ] || rm -f Makefile
if [ ! -f Makefile ]; then
  # _GNU_SOURCE: genesys is C++11 and calls usleep(), which Cygwin's headers
  # hide in strict -std=c++11 mode.
  BACKENDS="$BACKENDS" PRELOADABLE_BACKENDS="$BACKENDS" CFLAGS="-g -O2 $RELAX" \
    CXXFLAGS="-g -O2 -D_GNU_SOURCE" ./configure \
    --prefix=/opt/sane --sysconfdir=/etc \
    --disable-shared --enable-static --enable-preload --enable-pthread \
    --disable-locking --disable-ipv6 --with-usb \
    --without-snmp --without-avahi --without-gphoto2 --without-v4l \
    --without-libcurl --without-poppler-glib --without-systemd \
    > /home/build/configure.log 2>&1 || { tail -40 /home/build/configure.log; exit 1; }
  # The list of built-in drivers (backend/dll-preload.h) is generated once and
  # not refreshed by make, so start the backend folder over.
  make -C backend clean > /dev/null 2>&1 || true
  rm -f backend/dll-preload.h
  echo "$BACKENDS" > .backends
fi
# The scan reader must be a thread, not a fork()ed child: a child process does
# not inherit libusb's WinUSB handle. configure refuses USE_PTHREAD on Cygwin
# because pthread_t is a pointer rather than an integer, but sanei_thread.c
# only casts and compares it, which works for pointers. So force it on.
sed -i 's|^/\* #undef USE_PTHREAD \*/$|#define USE_PTHREAD "yes"|' include/sane/config.h
grep -n 'USE_PTHREAD' include/sane/config.h
# Build only what scanimage needs. The top-level "make" also enters tools/,
# which fails on Cygwin (it looks for "sane-desc" without the .exe suffix).
: > /home/build/make.log
for d in include lib sanei backend frontend; do
  make -C $d -j8 >> /home/build/make.log 2>&1 || {
    grep -n -E 'error:|\*\*\*|undefined reference' /home/build/make.log | head -40; exit 1; }
done
echo BUILD OK
ls -la frontend/scanimage.exe

# Copy the result next to the app. Existing config files are left alone.
DEST="/cygdrive/d/Projects/CanoScan LiDE 20/sane"
mkdir -p "$DEST/bin" "$DEST/etc/sane.d"
# genesys is C++, so scanimage also needs the C++ runtime DLLs beside it.
cp frontend/scanimage.exe /bin/cygwin1.dll /bin/cyggcc_s-seh-1.dll /bin/cygstdc++-6.dll \
   /bin/cygiconv-2.dll /bin/cygintl-8.dll /bin/kill.exe "$DEST/bin/"   # kill: the Stop button
strip "$DEST/bin/scanimage.exe"       # 27 MB with debug symbols, 3 MB without
rm -f "$DEST/bin/cygusb-1.0.dll"      # libusb is linked in statically now
for b in $BACKENDS; do
  [ -f "$DEST/etc/sane.d/$b.conf" ] || cp backend/$b.conf "$DEST/etc/sane.d/"
done
printf '%s\n' $BACKENDS > "$DEST/etc/sane.d/dll.conf"
mkdir -p "$DEST/tmp"                  # canon_lide70 spools each scan in /tmp = sane/tmp
cp COPYING "$DEST/COPYING-sane.txt"
echo BUNDLED to "$DEST"
