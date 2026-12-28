# -*- mode: python ; coding: utf-8 -*-
#
# PyInstaller spec for both GUIs.
#
#   APP=scraper pyinstaller bundle/gui.spec     (default)
#   APP=cleaner pyinstaller bundle/gui.spec
#
# DEBUG_BUILD=1 enables the console window and adds "-debug" to the name.
#
# Windows gets a single exe. Linux gets a folder, which make_appimage.sh turns
# into an AppImage (a single file inside an AppImage would unpack twice).

import os
import sys
from PyInstaller.utils.hooks import collect_data_files

APPS = {
    "scraper": {
        "name": "GmailScraper",
        "icon": "gmail_scraper/gui/assets/icon.ico",
        "logo": "gmail_scraper/resources/logo_transparent_120.png",
    },
    "cleaner": {
        "name": "GmailCleaner",
        "icon": "gmail_cleaner/resources/icon.ico",
        "logo": "gmail_cleaner/resources/logo_transparent_120.png",
    },
}

app_id = os.environ.get("APP", "scraper")
app = APPS[app_id]
is_debug = bool(os.environ.get("DEBUG_BUILD"))
is_linux = sys.platform.startswith("linux")
exe_name = app["name"] + ("-debug" if is_debug else "")

# Paths are anchored to this file (SPECPATH), so the build works from any directory
repo_root = os.path.abspath(os.path.join(SPECPATH, ".."))
icon_path = os.path.join(repo_root, app["icon"])

datas = collect_data_files("customtkinter")
# Window icons, at the same relative paths as in the source tree
datas += [(os.path.join(repo_root, app[key]), os.path.dirname(app[key])) for key in ("icon", "logo")]

a = Analysis(
    [os.path.join(SPECPATH, app_id + "_main.py")],
    pathex=[repo_root],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "googleapiclient",
        "googleapiclient.discovery",
        "googleapiclient.http",
        "googleapiclient.errors",
        "google.auth",
        "google.auth.transport.requests",
        "google.oauth2.credentials",
        "google_auth_oauthlib",
        "google_auth_oauthlib.flow",
        "customtkinter",
        "darkdetect",
        "PIL._tkinter_finder",
        "packaging",
        "packaging.version",
        "packaging.specifiers",
        "packaging.requirements",
        # sqlite3 is stdlib but sometimes missed
        "_sqlite3",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[os.path.join(SPECPATH, "linux_env_hook.py")] if is_linux else [],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe_options = dict(
    name=exe_name,
    debug=is_debug,
    bootloader_ignore_signals=False,
    strip=False,
    upx=not is_linux,          # UPX can corrupt Linux shared libraries
    console=is_debug,          # True only in DEBUG_BUILD; always False for releases
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon_path,
)

if is_linux:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, **exe_options)
    COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name=exe_name)
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], runtime_tmpdir=None, **exe_options)
