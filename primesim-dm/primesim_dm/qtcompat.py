"""Load whichever Qt binding is installed and give one surface for it.

The same order and the same four bindings as the channel tool (chanxt),
which runs on the site's Python 3.8 with PyQt5: PyQt5, PySide6, PySide2,
PyQt6.  Only ``terminate --gui`` imports this; the rest of primesim-dm needs
nothing but the standard library.
"""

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
    except ImportError as exc:  # depends on the environment
        _ERRORS.append("%s: %s" % (_name, exc))

if not BINDING:  # depends on the environment
    raise ImportError(
        "terminate --gui needs PyQt5, PyQt6, PySide2 or PySide6.\n"
        "Without one, use: terminate --gui html -o term.html\nTried:\n  "
        + "\n  ".join(_ERRORS))


def exec_(obj):
    """``exec_()`` on Qt5, ``exec()`` on Qt6."""
    run = getattr(obj, "exec", None) or getattr(obj, "exec_")
    return run()
