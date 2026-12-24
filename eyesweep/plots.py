"""Line and scatter plots drawn with Qt only."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .qtcompat import QtCore, QtGui, QtWidgets

Qt = QtCore.Qt
COLOURS = ("#257de0", "#f47230", "#00b894", "#f2a600")  # told apart with colour-blind vision in this order
INK, MUTED, GRID = "#191919", "#666666", "#dddddd"


def ticks(lo: float, hi: float, n: int):
    raw = (hi - lo) / n
    power = 10.0 ** math.floor(math.log10(raw))
    step = next(m * power for m in (1, 2, 5, 10) if m * power >= raw * 0.999)
    k = math.ceil(lo / step - 1e-9)
    while k * step <= hi + step * 1e-9:
        yield k * step
        k += 1


@dataclass
class Series:
    name: str  # "" = not in the legend
    colour: str
    x: Sequence[float]
    y: Sequence[float]
    dashed: bool = False
    dots: bool = False
    labels: Optional[Sequence[str]] = None  # per point, for the pointer's text


class Plot(QtWidgets.QWidget):
    """Title, legend, axes, series; the pointer shows the values under it."""

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumSize(340, 185)
        self.setMouseTracking(True)
        self.title = self.x_title = self.note = ""
        self.series: List[Series] = []
        self.mark: Optional[Tuple[float, str]] = None
        self.floor: Optional[float] = None
        self.mouse = None

    def show_series(self, title: str, x_title: str, series: List[Series], mark=None, floor=None, note="") -> None:
        self.title, self.x_title, self.series, self.mark = title, x_title, series, mark
        self.floor, self.note = floor, note
        self.update()

    def mouseMoveEvent(self, event) -> None:
        self.mouse = event.pos()
        self.update()

    def leaveEvent(self, _event) -> None:
        self.mouse = None
        self.update()

    def _ranges(self):
        xs = [float(v) for s in self.series for v in s.x]
        ys = [float(v) for s in self.series for v in s.y]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        if self.floor is not None:
            y0, y1 = max(y0, self.floor), max(y1, self.floor + 1)
        dots = any(s.dots for s in self.series)
        gap = max((x1 - x0) * 0.06, abs(x1) * 1e-3, 1e-9) if dots else 0.0
        pad = max((y1 - y0) * 0.08, abs(y1) * 1e-3, 1e-6)
        return x0 - gap, max(x1 + gap, x0 + 1e-9), y0 - pad, y1 + pad

    def paintEvent(self, _event) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.fillRect(self.rect(), QtGui.QColor("#ffffff"))
        p.setPen(QtGui.QColor(INK))
        wide = self.width() - 16
        p.drawText(QtCore.QRectF(8, 4, wide, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.title, Qt.ElideRight, wide))
        if not any(len(s.x) for s in self.series):
            p.setPen(QtGui.QColor(MUTED))
            p.drawText(QtCore.QRectF(self.rect()).adjusted(20, 20, -20, -20), Qt.AlignCenter | Qt.TextWordWrap, self.note)
            p.end()
            return
        x, y = 8.0, 34.0
        for s in self.series:
            if not s.name:
                continue
            need = 34 + p.fontMetrics().boundingRect(s.name).width() + 14
            if x > 8 and x + need > self.width():
                x, y = 8.0, y + 18
            self._pen(p, s)
            if s.dots:
                p.setBrush(QtGui.QColor(s.colour))
                p.drawEllipse(QtCore.QPointF(x + 18, y), 4, 4)
                p.setBrush(Qt.NoBrush)
            else:
                p.drawLine(QtCore.QPointF(x, y), QtCore.QPointF(x + 26, y))
            p.setPen(QtGui.QColor(INK))
            p.drawText(QtCore.QPointF(x + 31, y + 5), s.name)
            x += need
        top = y + 14 if any(s.name for s in self.series) else 30
        box = QtCore.QRectF(52, top, self.width() - 66, self.height() - top - 42)
        x0, x1, y0, y1 = self._ranges()

        def at(a, b):
            return QtCore.QPointF(box.left() + (a - x0) / (x1 - x0) * box.width(),
                                  box.bottom() - (b - y0) / (y1 - y0) * box.height())

        for v in ticks(y0, y1, max(2, int(box.height() / 34))):
            p.setPen(QtGui.QColor(GRID))
            p.drawLine(at(x0, v), at(x1, v))
            p.setPen(QtGui.QColor(MUTED))
            p.drawText(QtCore.QRectF(0, at(x0, v).y() - 9, 47, 18), Qt.AlignRight | Qt.AlignVCenter, f"{v:.5g}")
        for v in ticks(x0, x1, max(2, int(box.width() / 70))):
            p.setPen(QtGui.QColor(GRID))
            p.drawLine(at(v, y0), at(v, y1))
            p.setPen(QtGui.QColor(MUTED))
            p.drawText(QtCore.QRectF(at(v, y0).x() - 30, box.bottom() + 3, 60, 18), Qt.AlignCenter, f"{v:.4g}")
        p.drawText(QtCore.QRectF(box.left(), box.bottom() + 21, box.width(), 18), Qt.AlignCenter, self.x_title)
        if self.mark and x0 <= self.mark[0] <= x1:
            p.setPen(QtGui.QPen(QtGui.QColor(MUTED), 1, Qt.DotLine))
            p.drawLine(at(self.mark[0], y0), at(self.mark[0], y1))
            p.setPen(QtGui.QColor(MUTED))
            p.drawText(QtCore.QPointF(at(self.mark[0], y1).x() + 4, box.top() + 12), self.mark[1])
        p.save()
        p.setClipRect(box.adjusted(-6, -6, 6, 6))
        for s in self.series:
            points = [at(a, max(float(b), y0)) for a, b in zip(s.x, s.y)]
            if s.dots:
                p.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 1.5))
                p.setBrush(QtGui.QColor(s.colour))
                for q in points:
                    p.drawEllipse(q, 5, 5)
                p.setBrush(Qt.NoBrush)
            else:
                self._pen(p, s)
                p.drawPolyline(QtGui.QPolygonF(points))
        p.restore()
        if self.mouse is not None and box.contains(QtCore.QPointF(self.mouse)):
            self._pointer(p, box, at, x0, x1)
        p.end()

    @staticmethod
    def _pen(p, s: Series) -> None:
        pen = QtGui.QPen(QtGui.QColor(s.colour), 2)
        if s.dashed:
            pen.setStyle(Qt.DashLine)
        p.setPen(pen)

    def _pointer(self, p, box, at, x0, x1) -> None:
        lines = []
        dots = [(s, k) for s in self.series if s.dots for k in range(len(s.x))]
        if dots:
            def far(item):
                q = at(item[0].x[item[1]], item[0].y[item[1]])
                return (q.x() - self.mouse.x()) ** 2 + (q.y() - self.mouse.y()) ** 2

            s, k = min(dots, key=far)
            if far((s, k)) > 400:
                return
            lines = [s.labels[k] if s.labels else s.name, f"{s.x[k]:.4g}, {s.y[k]:.4g}"]
        else:
            x = x0 + (self.mouse.x() - box.left()) / box.width() * (x1 - x0)
            p.setPen(QtGui.QColor(MUTED))
            p.drawLine(QtCore.QPointF(self.mouse.x(), box.top()), QtCore.QPointF(self.mouse.x(), box.bottom()))
            lines = [f"{x:.4g}"]
            for s in self.series:
                k = min(range(len(s.x)), key=lambda i: abs(s.x[i] - x))
                lines.append(f"{s.labels[0] if s.labels else s.name}: {float(s.y[k]):.4g}")
        size = p.fontMetrics()
        w = max(size.boundingRect(t).width() for t in lines) + 16
        h = 17 * len(lines) + 8
        left = self.mouse.x() + 12 if self.mouse.x() + 12 + w < self.width() else self.mouse.x() - 12 - w
        rect = QtCore.QRectF(max(left, 0), min(max(self.mouse.y() - h / 2, 2), self.height() - h - 2), w, h)
        p.setPen(QtGui.QColor(GRID))
        p.setBrush(QtGui.QColor("#ffffff"))
        p.drawRect(rect)
        p.setPen(QtGui.QColor(INK))
        for i, t in enumerate(lines):
            p.drawText(QtCore.QPointF(rect.left() + 8, rect.top() + 17 * (i + 1)), t)
