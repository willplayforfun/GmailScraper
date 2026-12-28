#!/usr/bin/env bash
# Package a PyInstaller folder from dist/ as an AppImage.
#
#   bundle/make_appimage.sh NAME LOGO_PNG
#
# NAME is the folder and executable in dist/, e.g. GmailScraper. APPIMAGETOOL
# is the path to appimagetool (default: the one on PATH).
set -euo pipefail

name=$1
logo=$2
tool=${APPIMAGETOOL:-appimagetool}
appdir=build/$name.AppDir

rm -rf "$appdir"
mkdir -p "$appdir/usr/lib"
cp -a "dist/$name" "$appdir/usr/lib/$name"
cp "$logo" "$appdir/$name.png"

cat > "$appdir/$name.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=$name
Exec=$name
Icon=$name
Categories=Utility;
Terminal=false
DESKTOP

cat > "$appdir/AppRun" <<APPRUN
#!/bin/sh
exec "\$(dirname "\$(readlink -f "\$0")")/usr/lib/$name/$name" "\$@"
APPRUN
chmod +x "$appdir/AppRun"

# extract-and-run: CI runners have no FUSE
ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN=1 "$tool" "$appdir" "dist/$name-x86_64.AppImage"
