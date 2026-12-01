"""Reusable widgets: check lists and combo helpers."""

from __future__ import annotations

from typing import List, Optional, Sequence

from .qtcompat import QtCore, QtGui, QtWidgets, Signal

BAD = QtGui.QColor("#fbe0de")


def combo(items: Sequence[str], current: str = "", editable: bool = False,
          data: Optional[Sequence[str]] = None) -> QtWidgets.QComboBox:
    cb = QtWidgets.QComboBox()
    cb.setEditable(editable)
    for i, text in enumerate(items):
        cb.addItem(text, data[i] if data else text)
    set_combo(cb, current)
    return cb


def set_combo(cb: QtWidgets.QComboBox, value: str) -> None:
    idx = cb.findData(value)
    if idx < 0:
        idx = cb.findText(value)
    if idx >= 0:
        cb.setCurrentIndex(idx)
    elif cb.isEditable():
        cb.setEditText(value)


def combo_value(cb: QtWidgets.QComboBox) -> str:
    if cb.isEditable():
        text = cb.currentText().strip()
        idx = cb.findText(text)
        return cb.itemData(idx) if idx >= 0 and cb.itemData(idx) is not None else text
    data = cb.currentData()
    return data if data is not None else cb.currentText()


def small_button(text: str, tip: str = "") -> QtWidgets.QPushButton:
    b = QtWidgets.QPushButton(text)
    b.setToolTip(tip)
    b.setSizePolicy(QtWidgets.QSizePolicy.Maximum, QtWidgets.QSizePolicy.Fixed)
    return b


# ----------------------------------------------------------------------
# check list (facets)
# ----------------------------------------------------------------------


class CheckList(QtWidgets.QWidget):
    """A titled, scrollable list of check boxes with All / None."""

    changed = Signal()

    def __init__(self, title: str, parent=None, height: int = 130) -> None:
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        head = QtWidgets.QHBoxLayout()
        self.title = QtWidgets.QLabel(f"<b>{title}</b>")
        head.addWidget(self.title)
        head.addStretch(1)
        self.btn_all = QtWidgets.QToolButton()
        self.btn_all.setText("All")
        self.btn_none = QtWidgets.QToolButton()
        self.btn_none.setText("None")
        head.addWidget(self.btn_all)
        head.addWidget(self.btn_none)
        lay.addLayout(head)
        self.list = QtWidgets.QListWidget()
        self.list.setMaximumHeight(height)
        self.list.setUniformItemSizes(True)
        lay.addWidget(self.list)
        self._mute = False
        self.btn_all.clicked.connect(lambda: self._set_all(True))
        self.btn_none.clicked.connect(lambda: self._set_all(False))
        self.list.itemChanged.connect(self._on_item)

    def set_items(self, items: Sequence[str], checked: Optional[Sequence[str]] = None,
                  labels: Optional[dict] = None) -> None:
        """Replace the entries; keep ``checked`` (all when None) ticked."""
        self._mute = True
        self.list.clear()
        chosen = set(items if checked is None else checked)
        for value in items:
            it = QtWidgets.QListWidgetItem((labels or {}).get(value, value or "(basic)"))
            it.setData(QtCore.Qt.UserRole, value)
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Checked if value in chosen else QtCore.Qt.Unchecked)
            self.list.addItem(it)
        self._mute = False

    def values(self) -> List[str]:
        return [self.list.item(i).data(QtCore.Qt.UserRole) for i in range(self.list.count())]

    def checked(self) -> List[str]:
        out = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.checkState() == QtCore.Qt.Checked:
                out.append(it.data(QtCore.Qt.UserRole))
        return out

    def set_checked(self, values: Sequence[str]) -> None:
        self._mute = True
        chosen = set(values)
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setCheckState(QtCore.Qt.Checked if it.data(QtCore.Qt.UserRole) in chosen
                             else QtCore.Qt.Unchecked)
        self._mute = False
        self.changed.emit()

    def _set_all(self, on: bool) -> None:
        self.set_checked(self.values() if on else [])

    def _on_item(self, _item) -> None:
        if not self._mute:
            self.changed.emit()


def heat_colour(value: float, lo: float, hi: float) -> QtGui.QColor:
    """White at ``lo`` and below, deep red at ``hi`` and above."""
    if value != value:  # NaN
        return QtGui.QColor("#f0f0f0")
    t = 0.0 if hi <= lo else min(1.0, max(0.0, (value - lo) / (hi - lo)))
    r = 255 - int(t * (255 - 196))
    g = 255 - int(t * (255 - 40))
    b = 255 - int(t * (255 - 40))
    return QtGui.QColor(r, g, b)
