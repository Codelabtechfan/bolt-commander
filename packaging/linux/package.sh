#!/bin/bash
# Build Linux packages from a PyInstaller BoltCommander binary.
# Usage: package.sh [binary] [version] [output-dir]
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BIN="${1:-$ROOT/dist/BoltCommander}"
VERSION="${2:-}"
OUT="${3:-$ROOT/dist/linux}"
PKG="${ROOT}/packaging"

if [[ -z "$VERSION" ]]; then
    VERSION="$(grep -oP '^VERSION = "\K[^"]+' "$ROOT/droid_commander.py")"
fi
if [[ ! -x "$BIN" && ! -f "$BIN" ]]; then
    echo "missing binary: $BIN" >&2
    exit 1
fi
chmod +x "$BIN"
mkdir -p "$OUT"
rm -rf "$OUT"/*
ARCH=x86_64
DEB_ARCH=amd64
PKGNAME=bolt-commander
REL=1

install_payload() {
    local dest="$1"
    install -Dm755 "$BIN" "$dest/usr/bin/bolt-commander"
    install -Dm644 "$PKG/bolt-commander.desktop" "$dest/usr/share/applications/bolt-commander.desktop"
    install -Dm644 "$PKG/bolt-commander.png" "$dest/usr/share/icons/hicolor/256x256/apps/bolt-commander.png"
    install -Dm644 "$PKG/linux/99-bolt-commander.rules" "$dest/usr/lib/udev/rules.d/99-bolt-commander.rules"
}

# --- portable tarball ---
TDIR="$OUT/BoltCommander-linux-${ARCH}"
rm -rf "$TDIR"
mkdir -p "$TDIR/udev"
install -Dm755 "$BIN" "$TDIR/BoltCommander"
ln -s BoltCommander "$TDIR/bolt-commander"
install -Dm644 "$PKG/bolt-commander.desktop" "$TDIR/bolt-commander.desktop"
install -Dm644 "$PKG/bolt-commander.png" "$TDIR/bolt-commander.png"
install -Dm644 "$PKG/linux/99-bolt-commander.rules" "$TDIR/udev/99-bolt-commander.rules"
cat > "$TDIR/README-linux.txt" << READMES
BOLT Commander ${VERSION} for Linux (x86_64)

This folder is the portable tarball. You can also install a .deb (Debian,
Ubuntu and similar) or a .pkg.tar.zst / PKGBUILD (Arch, Manjaro and similar),
or run the AppImage.

Quick start
-----------
1. Install BlueZ and start the Bluetooth service:
     Debian/Ubuntu:  sudo apt install bluez
                     sudo systemctl enable --now bluetooth
     Arch:           sudo pacman -S bluez bluez-utils
                     sudo systemctl enable --now bluetooth
2. Add yourself to the bluetooth group, then log out and back in:
     sudo usermod -aG bluetooth "\$USER"
3. Install the udev rules (once):
     sudo cp udev/99-bolt-commander.rules /etc/udev/rules.d/
     sudo udevadm control --reload-rules
     sudo udevadm trigger
4. Do not pair the robot in the system Bluetooth settings. Wake it, keep it
   close, and press SCAN in the app. The app connects by itself.
5. Run ./BoltCommander  (or ./bolt-commander)

Optional user install (no root, except the udev rules above):
  mkdir -p ~/.local/bin ~/.local/share/applications ~/.local/share/icons/hicolor/256x256/apps
  cp BoltCommander ~/.local/bin/bolt-commander
  chmod +x ~/.local/bin/bolt-commander
  cp bolt-commander.desktop ~/.local/share/applications/
  cp bolt-commander.png ~/.local/share/icons/hicolor/256x256/apps/
  # If ~/.local/bin is on your PATH, you can start "BOLT Commander" from the menu
  # after: update-desktop-database ~/.local/share/applications  (if you have it)

Saves go in \$XDG_CONFIG_HOME/bolt-commander, or ~/.config/bolt-commander if
that variable is not set. This is separate from Bot Commander's save folder.

The in-app updater can replace this portable binary (or an AppImage). If you
installed the .deb or the Arch package, update by installing the new package
instead (or switch to the AppImage).
READMES
cat > "$TDIR/install.sh" << 'INSTALL'
#!/bin/bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
BINDIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
APPDIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICONDIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/256x256/apps"
mkdir -p "$BINDIR" "$APPDIR" "$ICONDIR"
install -Dm755 "$HERE/BoltCommander" "$BINDIR/bolt-commander"
install -Dm644 "$HERE/bolt-commander.desktop" "$APPDIR/bolt-commander.desktop"
install -Dm644 "$HERE/bolt-commander.png" "$ICONDIR/bolt-commander.png"
# Point the menu entry at the user-local binary
if command -v sed >/dev/null; then
    sed -i "s|^Exec=.*|Exec=$BINDIR/bolt-commander|" "$APPDIR/bolt-commander.desktop"
fi
echo "Installed bolt-commander to $BINDIR"
echo "Install Bluetooth udev rules with:"
echo "  sudo cp \"$HERE/udev/99-bolt-commander.rules\" /etc/udev/rules.d/"
echo "  sudo udevadm control --reload-rules && sudo udevadm trigger"
echo "  sudo usermod -aG bluetooth \"$USER\"   # then log out and back in"
INSTALL
chmod +x "$TDIR/install.sh"
TAR="$OUT/BoltCommander-linux-${ARCH}.tar.gz"
tar -C "$OUT" -czf "$TAR" "$(basename "$TDIR")"
SHA256="$(sha256sum "$TAR" | awk '{print $1}')"
echo "wrote $TAR"

# --- Debian .deb ---
DEBDIR="$OUT/${PKGNAME}_${VERSION}_${DEB_ARCH}"
rm -rf "$DEBDIR"
mkdir -p "$DEBDIR/DEBIAN" "$DEBDIR/usr/share/doc/$PKGNAME"
install_payload "$DEBDIR"
install -Dm644 "$PKG/linux/debian-copyright" "$DEBDIR/usr/share/doc/$PKGNAME/copyright"
install -Dm755 "$PKG/linux/debian-postinst" "$DEBDIR/DEBIAN/postinst"
SIZE_KB="$(du -sk "$DEBDIR" | awk '{print $1}')"
cat > "$DEBDIR/DEBIAN/control" << CTRL
Package: ${PKGNAME}
Version: ${VERSION}
Section: games
Priority: optional
Architecture: ${DEB_ARCH}
Depends: bluez, libportaudio2
Installed-Size: ${SIZE_KB}
Maintainer: Cookie Gamer <Codelabtechfan@users.noreply.github.com>
Homepage: https://github.com/Codelabtechfan/bolt-commander
Description: Unofficial fan app for Sphero BOLT and BOLT+
 Unofficial fan app to drive Sphero BOLT and BOLT+. Not affiliated
 with Sphero. Made by Cookie Gamer.
CTRL
DEB="$OUT/${PKGNAME}_${VERSION}_${DEB_ARCH}.deb"
dpkg-deb --build --root-owner-group "$DEBDIR" "$DEB"
echo "wrote $DEB"

# --- Arch PKGBUILD + .pkg.tar.zst ---
PKGBUILD="$OUT/PKGBUILD"
cat > "$PKGBUILD" << PKG
# Maintainer: Cookie Gamer <Codelabtechfan@users.noreply.github.com>
pkgname=${PKGNAME}
pkgver=${VERSION}
pkgrel=${REL}
pkgdesc='Unofficial fan app for Sphero BOLT and BOLT+'
arch=('x86_64')
url='https://github.com/Codelabtechfan/bolt-commander'
license=('custom')
depends=('bluez' 'bluez-utils' 'portaudio')
source=("BoltCommander-linux-x86_64.tar.gz::https://github.com/Codelabtechfan/bolt-commander/releases/download/v\${pkgver}/BoltCommander-linux-x86_64.tar.gz")
sha256sums=('${SHA256}')
install=bolt-commander.install

package() {
  cd "\$srcdir/BoltCommander-linux-x86_64"
  install -Dm755 BoltCommander "\$pkgdir/usr/bin/bolt-commander"
  install -Dm644 bolt-commander.desktop "\$pkgdir/usr/share/applications/bolt-commander.desktop"
  install -Dm644 bolt-commander.png "\$pkgdir/usr/share/icons/hicolor/256x256/apps/bolt-commander.png"
  install -Dm644 udev/99-bolt-commander.rules "\$pkgdir/usr/lib/udev/rules.d/99-bolt-commander.rules"
  install -Dm644 README-linux.txt "\$pkgdir/usr/share/doc/\$pkgname/README-linux.txt"
}
PKG
cat > "$OUT/bolt-commander.install" << 'INSTHOOK'
post_install() {
  echo "Add your user to the bluetooth group, then log out and back in:"
  echo "  sudo usermod -aG bluetooth $USER"
  echo "Do not pair the robot in the system Bluetooth settings; the app connects by itself."
}
post_upgrade() { post_install; }
INSTHOOK
echo "wrote $PKGBUILD"

# Prebuilt pacman package from the same payload (so Arch users can pacman -U
# without running makepkg). post_install in PKGBUILD is for makepkg users;
# the binary package includes an .INSTALL hook with the same message.
ARCHDIR="$OUT/archroot"
rm -rf "$ARCHDIR"
mkdir -p "$ARCHDIR"
install_payload "$ARCHDIR"
install -Dm644 "$TDIR/README-linux.txt" "$ARCHDIR/usr/share/doc/${PKGNAME}/README-linux.txt"
INSTALLED_SIZE="$(find "$ARCHDIR" -type f -printf '%s\n' | awk '{s+=$1} END {print s+0}')"
# .PKGINFO must be first in the archive for pacman
cat > "$OUT/.PKGINFO" << INFO
pkgname = ${PKGNAME}
pkgbase = ${PKGNAME}
pkgver = ${VERSION}-${REL}
pkgdesc = Unofficial fan app for Sphero BOLT and BOLT+
url = https://github.com/Codelabtechfan/bolt-commander
builddate = $(date -u +%s)
packager = BOLT Commander CI
size = ${INSTALLED_SIZE}
arch = x86_64
depend = bluez
depend = bluez-utils
license = custom
INFO
cat > "$OUT/.INSTALL" << 'INST'
post_install() {
  echo "Add your user to the bluetooth group, then log out and back in:"
  echo "  sudo usermod -aG bluetooth $USER"
  echo "Do not pair the robot in the system Bluetooth settings; the app connects by itself."
}
post_upgrade() { post_install; }
INST
PKGFILE="$OUT/${PKGNAME}-${VERSION}-${REL}-x86_64.pkg.tar.zst"
(
    cd "$OUT"
    LIST=".PKGINFO .INSTALL"
    # add payload files with usr/... paths
    (cd "$ARCHDIR" && find . -type f -o -type l | sed 's|^\./||') > "$OUT/.filelist"
    # shellcheck disable=SC2046
    tar --numeric-owner --owner=0 --group=0 --mtime="UTC 2026-01-01" \
        -cf - .PKGINFO .INSTALL -C "$ARCHDIR" $(cat "$OUT/.filelist") > "$OUT/.pkg.tar"
    if command -v zstd >/dev/null 2>&1; then
        zstd -19 -T0 -o "$PKGFILE" --rm "$OUT/.pkg.tar"
    else
        VENV="$OUT/.zstd-venv"
        if ! python3 -c "import zstandard" 2>/dev/null; then
            python3 -m venv "$VENV"
            "$VENV/bin/pip" install -q zstandard
        fi
        PY=${VENV:+$VENV/bin/python3}
        PY=${PY:-python3}
        # if venv was not needed, python3 already has zstandard
        if python3 -c "import zstandard" 2>/dev/null; then PY=python3; fi
        "$PY" - "$OUT/.pkg.tar" "$PKGFILE" <<'PYZSTD'
import os, sys
src, dst = sys.argv[1], sys.argv[2]
import zstandard as zstd
c = zstd.ZstdCompressor(level=19)
with open(src, "rb") as fin, open(dst, "wb") as fout:
    with c.stream_writer(fout) as w:
        while True:
            chunk = fin.read(1 << 20)
            if not chunk:
                break
            w.write(chunk)
os.remove(src)
print("compressed with python-zstandard")
PYZSTD
    fi
)
rm -f "$OUT/.PKGINFO" "$OUT/.INSTALL" "$OUT/.filelist"
echo "wrote $PKGFILE"

# --- AppImage ---
APPDIR="$OUT/BoltCommander.AppDir"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/256x256/apps"
install -Dm755 "$BIN" "$APPDIR/usr/bin/bolt-commander"
install -Dm644 "$PKG/bolt-commander.png" "$APPDIR/bolt-commander.png"
install -Dm644 "$PKG/bolt-commander.png" "$APPDIR/usr/share/icons/hicolor/256x256/apps/bolt-commander.png"
# AppImage desktop file: Exec and Icon must be relative names
sed 's|^Exec=.*|Exec=bolt-commander|; s|^Icon=.*|Icon=bolt-commander|' \
    "$PKG/bolt-commander.desktop" > "$APPDIR/bolt-commander.desktop"
cp "$APPDIR/bolt-commander.desktop" "$APPDIR/usr/share/applications/bolt-commander.desktop"
cat > "$APPDIR/AppRun" << 'APPRUN'
#!/bin/bash
HERE="$(dirname "$(readlink -f "$0")")"
export PATH="$HERE/usr/bin:${PATH:-}"
exec "$HERE/usr/bin/bolt-commander" "$@"
APPRUN
chmod +x "$APPDIR/AppRun"

TOOL="$OUT/appimagetool-x86_64.AppImage"
if [[ ! -x "$TOOL" ]]; then
    wget -q -O "$TOOL" "https://github.com/AppImage/appimagetool/releases/download/1.9.0/appimagetool-x86_64.AppImage" \
        || wget -q -O "$TOOL" "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"
    chmod +x "$TOOL"
fi
APPIMAGE="$OUT/BoltCommander-${VERSION}-x86_64.AppImage"
# Runners often have no FUSE
export ARCH=x86_64
export APPIMAGE_EXTRACT_AND_RUN=1
if ! "$TOOL" --appimage-extract-and-run "$APPDIR" "$APPIMAGE" 2>"$OUT/appimagetool.log"; then
    # fallback: extract appimagetool and run the inner binary
    TMPTOOL="$OUT/squashfs-root"
    rm -rf "$TMPTOOL"
    (cd "$OUT" && "$TOOL" --appimage-extract >/dev/null 2>&1) || true
    if [[ -x "$OUT/squashfs-root/AppRun" ]]; then
        "$OUT/squashfs-root/AppRun" "$APPDIR" "$APPIMAGE"
    else
        echo "appimagetool failed; see $OUT/appimagetool.log" >&2
        cat "$OUT/appimagetool.log" >&2 || true
        exit 1
    fi
fi
# Stable unversioned name too (handy for docs); keep the versioned file as the release asset
cp -f "$APPIMAGE" "$OUT/BoltCommander-x86_64.AppImage"
echo "wrote $APPIMAGE"

# Cleanup staging dirs but keep tarball folder? drop staging to shrink artifact
rm -rf "$DEBDIR" "$ARCHDIR" "$APPDIR" "$OUT/squashfs-root" "$TOOL" "$OUT/appimagetool.log" "$TDIR" "$OUT/.zstd-venv" "$OUT/.pkg.tar" "$OUT/BoltCommander-x86_64.AppImage"

echo
echo "Linux assets in $OUT:"
ls -lh "$OUT"
sha256sum "$OUT"/* 2>/dev/null || true
