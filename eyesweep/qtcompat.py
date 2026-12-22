"""Load whichever Qt binding is installed and expose one uniform surface.

Supports PyQt5, PyQt6, PySide2 and PySide6 so the tool runs on whatever the
site's EDA Python happens to ship.
"""

from __future__ import annotations

BINDING = ""
_ERRORS = []

for _name in ("PyQt5", "PySide6", "PySide2", "PyQt6"):
    try:
        if _name == "PyQt5":
            from PyQt5 import QtCore, QtGui, QtWidgets  # noqa: F401
            from PyQt5.QtCore import pyqtSignal as Signal  # noqa: F401
        elif _name == "PyQt6":
            from PyQt6 import QtCore, QtGui, QtWidgets  # noqa: F401
            from PyQt6.QtCore import pyqtSignal as Signal  # noqa: F401
        elif _name == "PySide6":
            from PySide6 import QtCore, QtGui, QtWidgets  # noqa: F401
            from PySide6.QtCore import Signal  # noqa: F401
        else:
            from PySide2 import QtCore, QtGui, QtWidgets  # noqa: F401
            from PySide2.QtCore import Signal  # noqa: F401
        BINDING = _name
        break
    except ImportError as exc:  # pragma: no cover - depends on the environment
        _ERRORS.append(f"{_name}: {exc}")

if not BINDING:  # pragma: no cover - depends on the environment
    raise ImportError(
        "eyesweep's GUI needs PyQt5, PyQt6, PySide2 or PySide6.\n"
        "Install one, e.g. 'pip install PyQt5'.\nTried:\n  "
        + "\n  ".join(_ERRORS)
    )
