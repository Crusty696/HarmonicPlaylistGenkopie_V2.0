"""Use the same MSVC runtime as HPG in PyInstaller's Qt-first collectors."""
import sys


if (sys.platform == "win32" and sys.argv
        and sys.argv[0].replace("\\", "/").lower().endswith("/pyinstaller/isolated/_child.py")):
    import ctypes

    # LOAD_LIBRARY_SEARCH_SYSTEM32. Keep the handle until the collector exits.
    _system_cpp_runtime = ctypes.WinDLL("msvcp140.dll", winmode=0x800)
