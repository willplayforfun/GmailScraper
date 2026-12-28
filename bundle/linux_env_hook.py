"""
PyInstaller runtime hook for Linux.

The bootloader points LD_LIBRARY_PATH at the bundled libraries. Programs we
start (the browser for OAuth, xdg-open) inherit it and can fail to load, so put
back the user's own value. This process has already loaded what it needs.
"""
import os

original = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
if original is None:
    os.environ.pop("LD_LIBRARY_PATH", None)
else:
    os.environ["LD_LIBRARY_PATH"] = original
