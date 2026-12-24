"""The window: settings on the left, cases / matrix / eye on the right."""

from __future__ import annotations

import os
import queue
import sys
import threading
import traceback
from dataclasses import replace

from . import ads, freq
from .config import COMMANDS, DIRECTIONS, PATTERNS, PLANES, PRBS, PRBS_ORDERS, VA_CUSTOM, Config, case_name
from .deck import deck_text
from .eye import picture
from .pattern import describe, lane_bits, seeds, slots
from .plots import COLOURS, Plot, Series, ticks
from .qtcompat import QtCore, QtGui, QtWidgets
from .report import METRICS, passes, ramp_colour, rgba, voltage_range, write_csv, write_eye_grid, write_html, write_matrix, write_setup
from .runner import Runner, load_waves

Qt = QtCore.Qt

#: group -> (setting, label, tooltip)
FORM = (
    ("Stack (bottom to top)", (
        ("t_bot_um", "1. Bottom plane thickness (µm)", ""),
        ("h_below_um", "2. Dielectric below the trace (µm)", "bottom plane to the trace's bottom"),
        ("t_trace_um", "2. Trace thickness (µm)", ""),
        ("h_above_um", "2. Dielectric above the trace (µm)", "trace's top to the top plane"),
        ("t_top_um", "3. Top plane thickness (µm)", ""),
        ("er", "Dielectric Dk", ""),
        ("tand", "Dielectric Df", ""),
        ("sigma", "Conductivity (S/m)", "copper 5.8e7"),
        ("planes", "Plane material", "conductor: same metal as the trace; pec: ideal, lossless planes"),
    )),
    ("Direction", (
        ("direction", "IN to OUT", "fan-out at IN: TX - section 1 - section 2 - RX; "
                                   "fan-out at OUT: TX - section 2 - section 1 - RX"),
    )),
    ("Section 1: fan-out (fixed)", (
        ("w1_um", "Width (µm)", ""), ("s1_um", "Space (µm)", ""), ("l1_mm", "Length (mm), 0 = none", "0: no fan-out, section 2 alone from IN to OUT"),
    )),
    ("Section 2 (sweep)", (
        ("w2_um", "Width (µm)", ""),
        ("s2_um", "Space sweep (µm)", "start:stop:step, or a list such as 5, 8, 12, or both"),
        ("l2_mm", "Length sweep (mm)", "start:stop:step, or a list such as 5, 10, 40, or both"),
    )),
    ("Signal", (
        ("data_rate_mtps", "Data rate (MT/s)", ""),
        ("vddq", "VDDQ (V)", ""),
        ("ramp_ps", "Rise / fall time 0-100 % (ps)", "straight edge from 0 to VDDQ at the source, constant slew rate"),
        ("pattern", "Pattern", "PRBS: the same sequence on every DQ, each from its own seed; V/A rotation: "
                               "each DQ in turn sends V while all others send its inverse A"),
        ("prbs_order", "PRBS order", "7 = PRBS7, one period of 2^7 - 1 bits; one step up doubles the run time"),
        ("custom_bits", "Custom bits", "0s and 1s, the V of the custom V/A rotation"),
    )),
    ("IN (TX) and OUT (RX, LTT: R to VSS)", (
        ("tx_r", "TX R (Ω)", "driver output resistance"),
        ("tx_c_pf", "TX C (pF)", "pad capacitance to ground"),
        ("rx_r", "RX R (Ω)", "ODT to VSS"),
        ("rx_c_pf", "RX C (pF)", "pad capacitance to ground"),
    )),
    ("Eye", (
        ("eye_height_mv", "Eye height (mV)", "eye width is measured at Vref ± half of this"),
        ("vref_start", "Vref start (V)", ""), ("vref_stop", "Vref stop (V)", ""),
        ("vref_step_mv", "Vref step (mV)", ""),
        ("target_ew_ps", "Target eye width (ps)", "pass / fail limit; 0 = none"),
        ("skip_bits", "Bits skipped at the start", "0 = every bit counts; otherwise that many first bits of the PRBS, or of each V/A slot, are left out"),
    )),
    ("Run", (
        ("work_dir", "Work dir", ""),
        ("command", "Command", "{deck} {deck_abs} {base} {dir} {cpu} are filled in; it runs in the case's folder"),
        ("cpu", "CPUs per run", ""), ("parallel", "Runs at once", "keep it within the licences you have"),
        ("timeout_min", "Time limit per run (min)", "0 = wait as long as it takes"),
        ("samples_per_ui", "Time steps per UI", ""),
        ("options", "Deck options", "copied to the top of every deck"),
        ("fsoptions", "Field solver options", "the .fsoptions line"),
    )),
)
CHOICES = {"pattern": PATTERNS, "prbs_order": [str(n) for n in PRBS_ORDERS], "planes": PLANES, "direction": DIRECTIONS}


class EyeView(QtWidgets.QWidget):
    """One eye with axes, Vref and the measured opening."""

    def __init__(self, title: str, v_range) -> None:
        super().__init__()
        self.title, self.v_range = title, v_range
        self.pic = self.image = None
        self.height_mv, self.note = 0.0, "drawing..."
        self.setMinimumSize(215, 195)

    def show_picture(self, pic, height_mv: float) -> None:
        rows, cols = pic.density.shape
        self._data = rgba(pic).tobytes()  # the image uses this memory
        self.image = QtGui.QImage(self._data, cols, rows, cols * 4, QtGui.QImage.Format_RGBA8888)
        pic.density = None
        self.pic, self.height_mv = pic, height_mv
        self.update()

    def paintEvent(self, _event) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHints(QtGui.QPainter.Antialiasing | QtGui.QPainter.SmoothPixmapTransform)
        p.fillRect(self.rect(), QtGui.QColor("#ffffff"))
        p.setPen(QtGui.QColor("#191919"))
        for i, text in enumerate(self.title.split("\n")):
            p.drawText(QtCore.QRectF(6, 3 + 18 * i, self.width() - 12, 18), Qt.AlignLeft | Qt.AlignVCenter, text)
        big = self.width() > 500
        left, below = 44, 44 if big else 24
        box = QtCore.QRectF(left, 46, self.width() - left - 10, self.height() - 46 - below)
        lo, hi = self.v_range

        def at(x, v):
            return QtCore.QPointF(box.left() + (x + 1) / 2 * box.width(),
                                  box.bottom() - (v - lo) / (hi - lo) * box.height())

        for v in ticks(lo, hi, 5):
            p.setPen(QtGui.QColor("#dddddd"))
            p.drawLine(at(-1, v), at(1, v))
            p.setPen(QtGui.QColor("#666666"))
            p.drawText(QtCore.QRectF(0, at(-1, v).y() - 9, left - 5, 18), Qt.AlignRight | Qt.AlignVCenter, f"{v:.3g}")
        for x in (-1, -0.5, 0, 0.5, 1):
            p.setPen(QtGui.QColor("#dddddd"))
            p.drawLine(at(x, lo), at(x, hi))
            p.setPen(QtGui.QColor("#666666"))
            p.drawText(QtCore.QRectF(at(x, lo).x() - 30, box.bottom() + 3, 60, 18), Qt.AlignCenter, f"{x:g}")
        if big:
            p.drawText(QtCore.QRectF(box.left(), box.bottom() + 22, box.width(), 18), Qt.AlignCenter,
                       "Time (UI), voltage (V)")
        if self.pic is None:
            p.drawText(box, Qt.AlignCenter, self.note)
            p.end()
            return
        pic = self.pic
        p.drawImage(QtCore.QRectF(at(-1, pic.v_max), at(1, pic.v_min)), self.image)
        a, b = pic.mask
        if b > a:
            half = self.height_mv / 2000
            p.setPen(QtGui.QPen(QtGui.QColor("#dc3c3d"), 2 if big else 1.2))
            p.drawRect(QtCore.QRectF(at(a, pic.vref + half), at(b, pic.vref - half)))
        p.end()



class OverlayView(QtWidgets.QWidget):
    """HSPICE and ADS at OUT around the largest difference."""

    COLOURS = (("HSPICE", "#257de0"), ("ADS", "#f47230"))

    def __init__(self, title: str, waves, lane: int, t0: float, t1: float, v_range) -> None:
        super().__init__()
        self.title, self.v_range, self.t0, self.t1 = title, v_range, t0, t1
        self.lines = []
        for time, volts in waves:
            a, b = time.searchsorted((t0, t1))
            self.lines.append((time[a:b], volts[a:b, lane]))
        self.setMinimumSize(420, 200)

    def paintEvent(self, _event) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.fillRect(self.rect(), QtGui.QColor("#ffffff"))
        p.setPen(QtGui.QColor("#191919"))
        p.drawText(8, 18, self.title)
        box = QtCore.QRectF(44, 28, self.width() - 56, self.height() - 70)
        lo, hi = self.v_range

        def at(t, v):
            return QtCore.QPointF(box.left() + (t - self.t0) / (self.t1 - self.t0) * box.width(),
                                  box.bottom() - (v - lo) / (hi - lo) * box.height())

        for v in ticks(lo, hi, 5):
            p.setPen(QtGui.QColor("#dddddd"))
            p.drawLine(at(self.t0, v), at(self.t1, v))
            p.setPen(QtGui.QColor("#666666"))
            p.drawText(QtCore.QRectF(0, at(0, v).y() - 9, 39, 18), Qt.AlignRight | Qt.AlignVCenter, f"{v:.3g}")
        for t in ticks(self.t0 * 1e9, self.t1 * 1e9, 6):
            p.setPen(QtGui.QColor("#dddddd"))
            p.drawLine(at(t * 1e-9, lo), at(t * 1e-9, hi))
            p.setPen(QtGui.QColor("#666666"))
            p.drawText(QtCore.QRectF(at(t * 1e-9, lo).x() - 30, box.bottom() + 3, 60, 18), Qt.AlignCenter, f"{t:.5g}")
        x, y = box.left(), box.bottom() + 32
        for (name, colour), (time, volt) in zip(self.COLOURS, self.lines):
            pen = QtGui.QPen(QtGui.QColor(colour), 2)
            if name == "ADS":
                pen.setStyle(Qt.DashLine)
            p.setPen(pen)
            p.drawPolyline(QtGui.QPolygonF([at(t, v) for t, v in zip(time, volt)]))
            p.drawLine(QtCore.QPointF(x, y), QtCore.QPointF(x + 28, y))
            p.setPen(QtGui.QColor("#191919"))
            p.drawText(QtCore.QPointF(x + 34, y + 5), name)
            x += 110
        p.setPen(QtGui.QColor("#666666"))
        p.drawText(QtCore.QPointF(x, y + 5), "Time (ns), voltage (V)")
        p.end()


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("eyesweep: min eye over space x length")
        self.fields = {}
        self.results, self.result_cfg = {}, None
        self.runner, self.thread, self.events = None, None, queue.Queue()
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self._drain)
        self.eye_cases, self.eye_queue = [], []
        self.eye_timer = QtCore.QTimer(self)  # one eye at a time: the window stays usable
        self.eye_timer.setInterval(0)
        self.eye_timer.timeout.connect(self._draw_next)

        split = QtWidgets.QSplitter()
        split.addWidget(self._settings_panel())
        split.addWidget(self._result_panel())
        split.setStretchFactor(1, 1)
        self.setCentralWidget(split)
        self.set_config(Config())
        self.resize(1320, 860)

    # -- building ------------------------------------------------------
    def _settings_panel(self):
        inner = QtWidgets.QWidget()
        col = QtWidgets.QVBoxLayout(inner)
        for group, rows in FORM:
            box = QtWidgets.QGroupBox(group)
            form = QtWidgets.QFormLayout(box)
            for name, label, tip in rows:
                if name in CHOICES:
                    w = QtWidgets.QComboBox()
                    w.addItems(CHOICES[name])
                    w.currentTextChanged.connect(self._refresh)
                elif name == "command":
                    w = QtWidgets.QComboBox()
                    w.setEditable(True)
                    w.addItems(COMMANDS)
                    w.setMinimumContentsLength(24)
                    w.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
                elif name == "options":
                    w = QtWidgets.QPlainTextEdit()
                    w.setFixedHeight(56)
                else:
                    w = QtWidgets.QLineEdit()
                    w.textChanged.connect(self._refresh)
                w.setToolTip(tip)
                self.fields[name] = w
                if name == "work_dir":
                    line = QtWidgets.QHBoxLayout()
                    line.addWidget(w)
                    line.addWidget(self._button("Browse...", self._browse))
                    form.addRow(label, line)
                else:
                    form.addRow(label, w)
            col.addWidget(box)
        col.addStretch(1)
        area = QtWidgets.QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(inner)
        area.setMinimumWidth(min(620, inner.sizeHint().width() + 30))
        return area

    def _result_panel(self):
        right = QtWidgets.QWidget()
        col = QtWidgets.QVBoxLayout(right)
        bar = QtWidgets.QHBoxLayout()
        self.btn_run = self._button("RUN", lambda: self.start())
        self.btn_run.setStyleSheet("font-weight: bold; padding: 6px 22px;")
        self.btn_stop = self._button("Stop", self.stop)
        self.btn_stop.setEnabled(False)
        self.btn_read = self._button("Read results in work dir", lambda: self.start(simulate=False))
        self.force = QtWidgets.QCheckBox("Simulate again")
        self.force.setToolTip("off: a case whose deck did not change uses its stored waveforms")
        for w in (self.btn_run, self.btn_stop, self.btn_read, self.force):
            bar.addWidget(w)
        bar.addStretch(1)
        for text, call in (("Preview deck...", self._preview), ("Open settings...", self._open),
                           ("Save settings...", self._save)):
            bar.addWidget(self._button(text, call))
        self.btn_report = self._button("Open report", self._report)
        self.btn_report.setEnabled(False)
        bar.addWidget(self.btn_report)
        col.addLayout(bar)
        self.info = QtWidgets.QLabel()
        self.info.setWordWrap(True)
        col.addWidget(self.info)
        self.progress = QtWidgets.QProgressBar()
        col.addWidget(self.progress)

        self.tabs = QtWidgets.QTabWidget()
        self.cases = QtWidgets.QTableWidget(0, 8)
        self.cases.setHorizontalHeaderLabels(["Space (µm)", "Length (mm)", "State", "Min EW (ps)", "Vref (V)",
                                              "Worst DQ", "Result", "Note"])
        self.cases.horizontalHeader().setStretchLastSection(True)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        runs = QtWidgets.QSplitter(Qt.Vertical)
        runs.addWidget(self.cases)
        runs.addWidget(self.log)
        runs.setStretchFactor(0, 3)
        self.tabs.addTab(runs, "Runs")

        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        self.metric = QtWidgets.QComboBox()
        self.metric.addItems([m[1] for m in METRICS])
        self.metric.currentIndexChanged.connect(self._fill_matrix)
        line = QtWidgets.QHBoxLayout()
        line.addWidget(self.metric, 1)
        self.btn_eyes = self._button("Draw eyes of the selected cells", self._draw_selected)
        line.addWidget(self.btn_eyes)
        self.btn_grid = self._button("Save them as HTML...", self._save_grid)
        self.btn_grid.setToolTip("the same grid on one page that zooms and pans; uses the lane chosen in the Eye tab")
        line.addWidget(self.btn_grid)
        lay.addLayout(line)
        line = QtWidgets.QHBoxLayout()
        line.addStretch(1)
        self.btn_table = self._button("Save table as CSV...", self._save_table)
        self.btn_table.setToolTip("the whole space x length table of the value chosen on the left")
        line.addWidget(self.btn_table)
        self.btn_setup = self._button("Save setup as TXT...", self._save_setup)
        self.btn_setup.setToolTip("the settings these results were made with; before any run, the ones on the left")
        line.addWidget(self.btn_setup)
        lay.addLayout(line)
        self.matrix = QtWidgets.QTableWidget()
        self.matrix.setStyleSheet("QTableWidget::item:selected { background: #f47230; color: #191919; }")
        self.matrix.cellDoubleClicked.connect(lambda *_: self._draw_selected())
        lay.addWidget(self.matrix)
        note = QtWidgets.QLabel("Darker is higher. Drag, Ctrl / Shift-click or click a heading to select "
                                       "cells (orange), then draw their eyes. "
                                       "FAIL: below the target. *: best Vref is at the edge of the sweep.")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.tabs.addTab(page, "Space x length")

        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        line = QtWidgets.QHBoxLayout()
        self.eye_lane = QtWidgets.QComboBox()
        self.eye_lane.currentIndexChanged.connect(self._draw_eyes)
        line.addWidget(QtWidgets.QLabel("Lane"))
        line.addWidget(self.eye_lane)
        line.addWidget(QtWidgets.QLabel("Every eye has the same voltage axis. Red box: opening at the eye height."))
        line.addStretch(1)
        lay.addLayout(line)
        self.eye_area = QtWidgets.QScrollArea()
        self.eye_area.setWidgetResizable(True)
        lay.addWidget(self.eye_area, 1)
        self.tabs.addTab(page, "Eye")

        self.pattern = QtWidgets.QPlainTextEdit()
        self.pattern.setReadOnly(True)
        self.pattern.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        self.tabs.addTab(self.pattern, "Pattern")
        self.tabs.addTab(self._freq_page(), "Frequency")
        self.tabs.addTab(self._ads_page(), "ADS check")
        col.addWidget(self.tabs, 1)
        return right

    def _freq_page(self):
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        line = QtWidgets.QHBoxLayout()
        self.btn_freq = self._button("Run frequency analysis", lambda: self.start_freq())
        self.btn_freq.setToolTip("one more, short run per case; stored in <case>/freq, the eye results stay")
        self.btn_freq_read = self._button("Read stored", lambda: self.start_freq(simulate=False))
        line.addWidget(self.btn_freq)
        line.addWidget(self.btn_freq_read)
        line.addWidget(QtWidgets.QLabel("Compare the eye width with"))
        self.freq_metric = QtWidgets.QComboBox()
        self.freq_metric.addItems([t for _, t, _ in freq.METRICS])
        self.freq_metric.setCurrentIndex(3)
        self.freq_metric.setMinimumContentsLength(30)
        self.freq_metric.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.freq_metric.currentIndexChanged.connect(self._freq_show)
        line.addWidget(self.freq_metric, 1)
        lay.addLayout(line)
        self.freq_note = QtWidgets.QLabel("Run the eye sweep first, then the frequency analysis with the same settings.")
        self.freq_note.setWordWrap(True)
        lay.addWidget(self.freq_note)
        split = QtWidgets.QSplitter(Qt.Vertical)
        self.freq_table = QtWidgets.QTableWidget()
        self.freq_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.freq_table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.freq_table.itemSelectionChanged.connect(self._freq_show)
        self.freq_table.setMinimumHeight(165)
        self.freq_table.verticalHeader().setDefaultSectionSize(22)
        split.addWidget(self.freq_table)
        plots = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(plots)
        grid.setContentsMargins(0, 0, 0, 0)
        self.freq_plots = [Plot() for _ in range(4)]
        for k, plot in enumerate(self.freq_plots):
            grid.addWidget(plot, k // 2, k % 2)
        split.addWidget(plots)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 3)
        lay.addWidget(split, 1)
        self.freq_results, self.freq_cfg, self.freq_cases = {}, None, []
        return page

    # -- frequency -----------------------------------------------------
    def start_freq(self, simulate: bool = True) -> None:
        if self.thread is not None:
            return
        cfg = self._checked()
        if cfg is None:
            return
        self.freq_results, self.freq_cfg, self.freq_cases = {}, cfg, []
        self._freq_fill()
        self._freq_bad = {}
        self._busy(True)
        self.progress.setMaximum(len(cfg.cases()))
        self.progress.setValue(0)
        self.freq_note.setText("Running..." if simulate else "Reading...")
        self._launch(freq.FreqRunner, cfg, simulate, self._freq_work)

    @staticmethod
    def _freq_work(runner, cfg, events) -> None:
        note = ""
        try:
            results = runner.run()
            if results and not runner.stopped:
                note = f"Also written: {freq.write_csv(cfg, results, cfg.out_dir)} and freq_curves next to it."
        except Exception:
            events.put(("log", traceback.format_exc()))
            note = "Failed, see the log in the Runs tab."
        events.put(("freq_end", note))

    def _freq_event(self, case, state, note, result) -> None:
        if result is not None:
            self.freq_results[case] = result
        elif state not in ("queued", "running"):
            self._freq_bad[case] = f"{state}: {note}" if note else state
        self.progress.setValue(len(self.freq_results) + len(self._freq_bad))

    def _freq_done(self, note: str) -> None:
        bad = self._freq_bad
        text = f"{len(self.freq_results)} of {len(self.freq_cfg.cases())} case(s). "
        if bad:
            first = next(iter(bad))
            text += f"{len(bad)} without a result, first {case_name(*first)}: {bad[first]}. "
        if any(r.ew_ps != r.ew_ps for r in self.freq_results.values()):
            text += "'not run': no eye simulation with these settings; the rebuilt eye width is used instead. "
        self.freq_note.setText(text + note)
        self._freq_fill()

    def _freq_fill(self) -> None:
        head, *rows = freq.table(self.freq_cfg, self.freq_results)
        self.freq_cases = [c for c in self.freq_cfg.cases() if c in self.freq_results]
        table = self.freq_table
        table.blockSignals(True)
        table.clear()
        table.setColumnCount(len(head))
        table.setRowCount(len(rows))
        table.setHorizontalHeaderLabels([h.replace(": ", ":\n") if ": " in h else h.replace(" (", "\n(") for h in head])
        for i, row in enumerate(rows):
            for j, text in enumerate(row):
                item = QtWidgets.QTableWidgetItem(text)
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                item.setToolTip(text)
                table.setItem(i, j, item)
        table.resizeColumnsToContents()
        table.blockSignals(False)
        for k, (key, title, _) in enumerate(freq.METRICS):
            r = freq.link(self.freq_results, key)
            self.freq_metric.setItemText(k, title + (f"   r = {r:+.2f}" if r == r else ""))
        if rows:
            table.selectRow(0)
        self._freq_show()

    def _freq_show(self, *_args) -> None:
        if self.freq_cfg is None:
            return
        cfg = self.freq_cfg
        chosen = [self.freq_cases[i.row()] for i in self.freq_table.selectionModel().selectedRows()
                  if i.row() < len(self.freq_cases)][:3]
        got = [self.freq_results[c] for c in chosen]
        name = lambda r: f"{r.space:g} µm, {r.length:g} mm"
        nyquist = (cfg.data_rate_mtps / 2000, "Nyquist")
        eye, line50, band, scatter = self.freq_plots
        empty = "Select up to three rows of the table."
        series = []
        for r, colour in zip(got, COLOURS):
            series.append(Series(name(r), colour, r.f / 1e9, freq.db(r.through[:, r.lane]),
                                 labels=[name(r) + " signal"]))
        for r, colour in zip(got, COLOURS):
            series.append(Series("dashed: crosstalk" if r is got[-1] else "", colour, r.f / 1e9,
                                 freq.db(r.cross[:, r.lane]), dashed=True, labels=[name(r) + " crosstalk"]))
        eye.show_series("Eye circuit, worst DQ: signal and all crosstalk (dB)", "Frequency (GHz)",
                        series, nyquist, -60, empty)
        series = []
        if got:
            r = got[0]
            series = [Series(n, c, r.f / 1e9, freq.db(v[:, r.lane]))
                      for n, c, v in zip(("S21", "S11", "Near-end crosstalk", "Far-end crosstalk"), COLOURS,
                                         (r.s21, r.s11, r.near, r.far))]
        line50.show_series("Channel only, 50 Ω" + (f": {name(got[0])}, DQ{got[0].lane} (dB)" if got else ""),
                           "Frequency (GHz)", series, nyquist, -60, empty)
        band.show_series("Eye width (ps) if only the crosstalk below a frequency existed", "Up to (GHz)",
                         [Series(name(r), c, [f / 1e9 for f, _ in r.band], [w for _, w in r.band])
                          for r, c in zip(got, COLOURS) if r.band], nyquist, None, empty)
        key, title, _ = freq.METRICS[self.freq_metric.currentIndex()]
        rest = [r for c, r in self.freq_results.items() if c not in chosen]
        dots = [Series("other cases" if got else "", "#a9a9a9", [r.metrics[key] for r in rest], [r.eye_ps for r in rest],
                       dots=True, labels=[name(r) for r in rest])] if rest else []
        dots += [Series(name(r), c, [r.metrics[key]], [r.eye_ps], dots=True, labels=[name(r)])
                 for r, c in zip(got, COLOURS)]
        link = freq.link(self.freq_results, key)
        scatter.show_series("Eye width (ps) of every case" + (f", r = {link:+.2f}" if link == link else ""), title, dots,
                            note="One dot per case.")

    def _ads_page(self):
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        line = QtWidgets.QHBoxLayout()
        line.addWidget(self._button("Export for ADS", self._ads_export))
        self.btn_compare = self._button("Compare ADS results", self._ads_compare)
        line.addWidget(self.btn_compare)
        self.btn_ads_folder = self._button("Open ADS folder", self._ads_folder)
        line.addWidget(self.btn_ads_folder)
        line.addStretch(1)
        lay.addLayout(line)
        self.ads_note = QtWidgets.QLabel(
            "Export writes the values, bit sequences and PWL files for ADS into <work dir>/ads. Save the ADS "
            "waveforms there as s5um_l40mm.csv (space, length), then compare.")
        self.ads_note.setWordWrap(True)
        lay.addWidget(self.ads_note)
        split = QtWidgets.QSplitter(Qt.Vertical)
        self.ads_table = QtWidgets.QTableWidget()
        self.ads_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.ads_table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.ads_table.itemSelectionChanged.connect(self._ads_show)
        split.addWidget(self.ads_table)
        self.ads_area = QtWidgets.QScrollArea()
        self.ads_area.setWidgetResizable(True)
        split.addWidget(self.ads_area)
        split.setStretchFactor(1, 3)
        lay.addWidget(split, 1)
        self.ads_rows, self.ads_cfg, self.ads_events = [], None, queue.Queue()
        self.ads_timer = QtCore.QTimer(self)
        self.ads_timer.setInterval(150)
        self.ads_timer.timeout.connect(self._ads_done)
        return page

    # -- ADS -----------------------------------------------------------
    def _ads_export(self) -> None:
        cfg = self._checked()
        if cfg is None:
            return
        try:
            folder = ads.export(cfg)
        except OSError as exc:
            self._warn(str(exc))
            return
        self.ads_note.setText(f"Written to {folder}: ads_setup.txt (start here), bitseq.txt, dq*_pwl.csv. "
                              "Save the ADS waveforms there as "
                              + ", ".join(f"{case_name(*c)}.csv" for c in ads.corners(cfg)) + ".")

    def _ads_folder(self) -> None:
        folder = ads.ads_dir(Config(work_dir=self.fields["work_dir"].text().strip() or ".",
                                    direction=self.fields["direction"].currentText(),
                                    l1_mm=self._fanout_mm()))
        if os.path.isdir(folder):
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(folder))
        else:
            self._warn("Nothing exported yet.")

    def _ads_compare(self) -> None:
        cfg = self._checked()
        if cfg is None:
            return
        files = ads.result_files(cfg)
        if not files:
            self._warn(f"No ADS result such as {case_name(*ads.corners(cfg)[0])}.csv in {ads.ads_dir(cfg)}.")
            return
        self.btn_compare.setEnabled(False)
        self.ads_note.setText(f"Reading {len(files)} ADS file(s)...")
        self.ads_cfg = cfg
        events = self.ads_events

        def work():
            try:
                rows = [ads.compare(cfg, case, path) for case, path in files]
                events.put((rows, ads.write_table(cfg, rows)))
            except Exception:
                events.put(([], traceback.format_exc()))

        threading.Thread(target=work, daemon=True).start()
        self.ads_timer.start()

    def _ads_done(self) -> None:
        try:
            self.ads_rows, note = self.ads_events.get_nowait()
        except queue.Empty:
            return
        self.ads_timer.stop()
        self.btn_compare.setEnabled(True)
        self.ads_note.setText(f"Also written: {note}. Click a row for its eyes." if self.ads_rows else note)
        head, *rows = ads.table(self.ads_cfg, self.ads_rows)
        self.ads_table.clear()
        self.ads_table.setColumnCount(len(head))
        self.ads_table.setRowCount(len(rows))
        self.ads_table.setHorizontalHeaderLabels(head)
        for i, row in enumerate(rows):
            for j, text in enumerate(row):
                item = QtWidgets.QTableWidgetItem(text)
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                item.setToolTip(text)
                self.ads_table.setItem(i, j, item)
        self.ads_table.resizeColumnsToContents()
        self.ads_table.setColumnWidth(2, min(self.ads_table.columnWidth(2), 260))
        good = [i for i, r in enumerate(self.ads_rows) if not r.problem]
        if good:
            self.ads_table.selectRow(good[0])
            self._ads_show()

    def _ads_show(self) -> None:
        chosen = self.ads_table.selectionModel().selectedRows()
        if not chosen or chosen[0].row() >= len(self.ads_rows):
            return
        r, cfg = self.ads_rows[chosen[0].row()], self.ads_cfg
        page = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(page)
        if r.problem:
            label = QtWidgets.QLabel(r.problem)
            label.setWordWrap(True)
            grid.addWidget(label)
        else:
            v_range = voltage_range({0: r.hspice, 1: r.ads})
            for i, (name, res, waves) in enumerate((("HSPICE", r.hspice, r.waves[0]), ("ADS", r.ads, r.waves[1]))):
                view = EyeView(f"{name}, DQ{r.hspice.lane}\n{res.lane_ew_ps[r.hspice.lane]:.1f} ps"
                               + (f" at {res.vref:.3f} V" if res.vref == res.vref else ""), v_range)
                view.show_picture(picture(cfg, res, waves[0], waves[1], r.hspice.lane, 900, 560), cfg.eye_height_mv)
                grid.addWidget(view, 0, i)
            lane, t = r.max_at
            grid.addWidget(OverlayView(f"DQ{lane} around the largest difference ({r.max_mv:.1f} mV), delay taken out",
                                       r.waves, lane, t - 6 * cfg.ui, t + 6 * cfg.ui, v_range), 1, 0, 1, 2)
        self.ads_area.setWidget(page)

    @staticmethod
    def _button(text, call):
        b = QtWidgets.QPushButton(text)
        b.clicked.connect(lambda *_: call())
        return b

    # -- settings ------------------------------------------------------
    def set_config(self, cfg: Config) -> None:
        for name, w in self.fields.items():
            value = getattr(cfg, name)
            text = f"{value:.10g}" if isinstance(value, float) else str(value)
            if isinstance(w, QtWidgets.QComboBox):
                if w.isEditable():
                    w.setEditText(text)
                else:
                    w.setCurrentText(text)
            elif isinstance(w, QtWidgets.QPlainTextEdit):
                w.setPlainText(text)
            else:
                w.setText(text)
        self._refresh()

    def config(self) -> Config:
        """Raises ValueError with every bad field named."""
        base, values, bad = Config(), {}, []
        labels = {name: f"{group}: {label}" for group, rows in FORM for name, label, _ in rows}
        for name, w in self.fields.items():
            text = (w.currentText() if isinstance(w, QtWidgets.QComboBox)
                    else w.toPlainText() if isinstance(w, QtWidgets.QPlainTextEdit) else w.text()).strip()
            kind = type(getattr(base, name))
            try:
                values[name] = kind(text)
                if kind is float and not abs(values[name]) < float("inf"):
                    raise ValueError
            except ValueError:
                bad.append(f"{labels[name]}: {text!r} is not a number")
        if bad:
            raise ValueError("\n".join(bad))
        return replace(base, **values)

    def _fanout_mm(self) -> float:
        try:
            return float(self.fields["l1_mm"].text())
        except ValueError:
            return Config.l1_mm

    def _refresh(self, *_args) -> None:
        if not hasattr(self, "info") or len(self.fields) < sum(len(r) for _, r in FORM):
            return
        custom = self.fields["pattern"].currentText() == VA_CUSTOM
        self.fields["custom_bits"].setEnabled(custom)
        self.fields["prbs_order"].setEnabled(not custom)
        try:
            cfg = self.config()
            for name in ("w1_um", "s1_um", "direction"):
                self.fields[name].setEnabled(cfg.fanout)
            problems = cfg.problems()
        except ValueError as exc:
            problems = str(exc).splitlines()
        if problems:
            self.info.setText("Check: " + "; ".join(problems))
            return
        level = cfg.voh
        text = ("" if cfg.fanout else "No fan-out: section 2 alone. ") + (f"{len(cfg.spaces())} spaces x {len(cfg.lengths())} lengths = {len(cfg.cases())} runs. "
                f"UI {cfg.ui * 1e12:.4g} ps. Source slew rate {cfg.vddq / cfg.ramp_ps * 1e3:.4g} V/ns. DC high level at OUT about {level:.3f} V (middle {level / 2:.3f} V).")
        if not cfg.vref_start <= level / 2 <= cfg.vref_stop:
            text += " The middle of the swing is outside the Vref sweep."
        self.info.setText(text)
        bits = lane_bits(cfg)
        head = f"{describe(cfg)}: {bits.shape[1]} bits, {bits.shape[1] * cfg.ui * 1e9:.4g} ns"
        size = bits.shape[1] * cfg.samples_per_ui * 175 / 1e6  # bytes a printed row takes
        head += f"\nThe simulator writes about {size:.0f} MB per run.\n\n"
        if cfg.pattern == PRBS:
            head += ("Every DQ sends the same PRBS from its own seed.\n\n       seed" + " " * max(cfg.prbs_order - 2, 1)
                     + "first bits\n" + "\n".join(f"DQ{i}    {seed}  {''.join(map(str, row[:64]))}..."
                                                  for i, (seed, row) in enumerate(zip(seeds(cfg), bits))))
        else:
            rows = slots(cfg.lanes)
            head += ("One slot (T) is the whole pattern V; A is its inverse.\n\n"
                     + "       " + " ".join(f"T{k}" for k in range(len(rows[0]))) + "\n"
                     + "\n".join(f"DQ{i}    " + " ".join(f"{c} " for c in row) for i, row in enumerate(rows)))
        self.pattern.setPlainText(head)

    def _checked(self):
        try:
            cfg = self.config()
            problems = cfg.problems()
        except ValueError as exc:
            problems = [str(exc)]
        if problems:
            self._warn("\n".join(problems))
            return None
        return cfg

    def _warn(self, text: str) -> None:
        QtWidgets.QMessageBox.warning(self, "eyesweep", text)

    def _browse(self) -> None:
        path = QtWidgets.QFileDialog.getExistingDirectory(self, "Work dir", self.fields["work_dir"].text())
        if path:
            self.fields["work_dir"].setText(path)

    def _open(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open settings", "", "Settings (*.json)")
        if path:
            self.load_file(path)

    def load_file(self, path: str) -> None:
        try:
            self.set_config(Config.load(path))
        except (OSError, ValueError) as exc:
            self._warn(f"{path}: {exc}")

    def _save(self) -> None:
        cfg = self._checked()
        if cfg is None:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save settings", "eyesweep.json", "Settings (*.json)")
        if path:
            try:
                cfg.save(path)
            except OSError as exc:
                self._warn(str(exc))

    def _preview(self) -> None:
        cfg = self._checked()
        if cfg is None:
            return
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("Deck of the first case")
        dlg.resize(820, 700)
        text = QtWidgets.QPlainTextEdit(deck_text(cfg, *cfg.cases()[0]))
        text.setReadOnly(True)
        text.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        QtWidgets.QVBoxLayout(dlg).addWidget(text)
        dlg.show()

    # -- running -------------------------------------------------------
    def start(self, simulate: bool = True) -> None:
        if self.thread is not None:
            return
        cfg = self._checked()
        if cfg is None:
            return
        self.results, self.result_cfg = {}, cfg
        self.rows = {case: i for i, case in enumerate(cfg.cases())}
        self.cases.setRowCount(len(self.rows))
        for (s, l), i in self.rows.items():
            for c, text in enumerate((f"{s:g}", f"{l:g}", "", "", "", "", "", "")):
                self.cases.setItem(i, c, QtWidgets.QTableWidgetItem(text))
        self.progress.setMaximum(len(self.rows))
        self.progress.setValue(0)
        self._ended = set()
        self.eye_cases = []
        self.eye_lane.blockSignals(True)
        self.eye_lane.clear()
        self.eye_lane.addItems(["Worst DQ of each case"] + [f"DQ{i}" for i in range(cfg.lanes)])
        self.eye_lane.blockSignals(False)
        self._draw_eyes()
        self._fill_matrix()
        self.btn_report.setEnabled(False)
        self._busy(True)
        self._launch(Runner, cfg, simulate, self._work)

    def _busy(self, on: bool) -> None:
        for b in (self.btn_run, self.btn_read, self.btn_freq, self.btn_freq_read):
            b.setEnabled(not on)
        self.btn_stop.setEnabled(on)

    def _launch(self, runner, cfg: Config, simulate: bool, work) -> None:
        self.events = events = queue.Queue()
        kind = "case" if runner is Runner else "freq"
        self.runner = runner(cfg, lambda *a: events.put((kind,) + a), lambda t: events.put(("log", t)),
                             force=self.force.isChecked(), simulate=simulate)
        self.thread = threading.Thread(target=work, args=(self.runner, cfg, events), daemon=True)
        self.thread.start()
        self.timer.start()

    @staticmethod
    def _work(runner, cfg, events) -> None:
        """Simulating, reading and writing the report all stay out of the window's thread."""
        report = ""
        try:
            results = runner.run()
            path = os.path.join(cfg.out_dir, "report.html")
            if results and not runner.stopped:
                events.put(("log", "all cases read; writing the report..."))
                write_csv(cfg, results, cfg.out_dir)
                if write_html(cfg, results, path, lambda: runner.stopped):
                    report = path
                    events.put(("log", f"written: {path}, summary.csv and matrix_*.csv next to it"))
            if results and not report:
                events.put(("log", "stopped, so no new report.html; 'Read results in work dir' writes it"))
        except Exception:
            report = ""
            events.put(("log", traceback.format_exc()))
        events.put(("end", report))

    def stop(self) -> None:
        if self.runner:
            self.runner.stop()
            self.btn_stop.setEnabled(False)
            self.log.appendPlainText("stopping; jobs already submitted to a queue go on there")

    def _drain(self) -> None:
        fresh = False
        while True:
            try:
                kind, *data = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self.log.appendPlainText(data[0])
            elif kind == "case":
                fresh = self._case_event(*data) or fresh
            elif kind == "freq":
                self._freq_event(*data)
            elif kind == "freq_end":
                self.timer.stop()
                problem = self.runner.problem
                self.thread = self.runner = None
                self._busy(False)
                self._freq_done(data[0])
                if problem:
                    self._warn(f"Not run: {problem}")
            else:
                self.timer.stop()
                problem = self.runner.problem
                self.thread = self.runner = None
                self.report_path = data[0]
                self._busy(False)
                self.btn_report.setEnabled(bool(data[0]))
                self.log.appendPlainText(f"finished: {len(self.results)} of {len(self.rows)} case(s) have a result")
                if self.results:
                    self.tabs.setCurrentIndex(1)
                if problem:
                    self._fill_matrix()
                    self._warn(f"{len(self.rows) - len(self.results)} case(s) were not run: {problem}")
        if fresh:
            self._fill_matrix()

    def _case_event(self, case, state, note, result) -> bool:
        i = self.rows[case]
        self.cases.item(i, 2).setText(state)
        self.cases.item(i, 7).setText(note)
        if state not in ("queued", "running"):
            self._ended.add(case)
            self.progress.setValue(len(self._ended))
        if result is None:
            return False
        self.results[case] = result
        ok = passes(self.result_cfg, result)
        for c, text in ((3, f"{result.ew_ps:.1f}"), (4, f"{result.vref:.3f}" if result.vref == result.vref else "none"),
                        (5, f"DQ{result.lane}"), (6, "" if ok is None else "PASS" if ok else "FAIL")):
            self.cases.item(i, c).setText(text)
        return True

    # -- results -------------------------------------------------------
    def _fill_matrix(self, *_args) -> None:
        cfg = self.result_cfg
        if cfg is None:
            return
        key, _title, digits = METRICS[self.metric.currentIndex()]
        spaces, lengths = cfg.spaces(), cfg.lengths()
        chosen = [(i.row(), i.column()) for i in self.matrix.selectedIndexes()]
        self.matrix.setRowCount(len(lengths))
        self.matrix.setColumnCount(len(spaces))
        self.matrix.setHorizontalHeaderLabels([f"{s:g} µm" for s in spaces])
        self.matrix.setVerticalHeaderLabels([f"{l:g} mm" for l in lengths])
        values = [v for v in (getattr(r, key) for r in self.results.values()) if v == v]
        lo, hi = (min(values), max(values)) if values else (0.0, 0.0)
        for i, l in enumerate(lengths):
            for j, s in enumerate(spaces):
                item = QtWidgets.QTableWidgetItem("")
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                item.setTextAlignment(Qt.AlignCenter)
                r = self.results.get((s, l))
                if r is not None:
                    v = getattr(r, key)
                    text = f"{v:.{digits}f}" if v == v else "none"
                    if passes(cfg, r) is False:
                        text += " FAIL"
                    item.setText(text + (" *" if r.at_edge else ""))
                    if v == v:
                        rgb = ramp_colour((v - lo) / (hi - lo) if hi > lo else 0.5)
                        dark = rgb[0] * .3 + rgb[1] * .59 + rgb[2] * .11 < 135
                        item.setBackground(QtGui.QColor(*rgb))
                        item.setForeground(QtGui.QColor("#ffffff" if dark else "#191919"))
                self.matrix.setItem(i, j, item)
                item.setSelected((i, j) in chosen)

    def _selected(self):
        cfg = self.result_cfg
        cells = [] if cfg is None else [(cfg.spaces()[i.column()], cfg.lengths()[i.row()])
                                        for i in self.matrix.selectedIndexes()]
        cells = [c for c in cells if c in self.results]
        if not cells:
            self._warn("Select one or more cells that have a result.")
        return cells

    def _save_as(self, title: str, path: str, kind: str, write) -> None:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, title, path, kind)
        if not path:
            return
        try:
            write(path)
        except OSError as exc:
            self._warn(f"Could not write {path}: {exc.strerror or exc}")
            return
        self.log.appendPlainText(f"written: {path}")

    def _save_table(self) -> None:
        cfg, key = self.result_cfg, METRICS[self.metric.currentIndex()][0]
        if cfg is None or not self.results:
            self._warn("There is no result yet. Press RUN or 'Read results in work dir' first.")
            return
        self._save_as("Save table", os.path.join(cfg.out_dir, f"matrix_{key}.csv"), "Table (*.csv)",
                      lambda path: write_matrix(cfg, self.results, key, path))

    def _save_setup(self) -> None:
        cfg = self.result_cfg
        if cfg is None or not self.results:
            try:
                cfg = self.config()
                problems = cfg.problems()
            except ValueError as exc:
                problems = [str(exc)]
            if problems:
                self._warn("\n".join(problems))
                return
        self._save_as("Save setup", os.path.join(cfg.out_dir, "setup.txt"), "Text (*.txt)",
                      lambda path: write_setup(cfg, path))

    def _save_grid(self) -> None:
        cases = self._selected()
        if not cases:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save eyes", os.path.join(self.result_cfg.out_dir, "eyes.html"), "Web page (*.html)")
        if path:
            self.save_grid(cases, path)

    def save_grid(self, cases, path: str) -> None:
        cfg, results, lane = self.result_cfg, dict(self.results), self.eye_lane.currentIndex() - 1
        done = queue.Queue()
        self.btn_grid.setEnabled(False)
        self.btn_grid.setText(f"Saving {len(cases)} eyes...")

        def work():
            try:
                done.put((write_eye_grid(cfg, results, cases, path, lane), ""))
            except Exception as exc:
                done.put((0, str(exc) or repr(exc)))

        def check():
            if done.empty():
                return
            timer.stop()
            timer.deleteLater()
            count, problem = done.get()
            self.btn_grid.setEnabled(True)
            self.btn_grid.setText("Save them as HTML...")
            if problem or not count:
                self._warn(f"{path}: {problem or 'no stored waveform for these cells'}")
                return
            self.log.appendPlainText(f"written: {path} ({count} eyes)")
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(os.path.abspath(path)))

        timer = QtCore.QTimer(self)
        timer.timeout.connect(check)
        timer.start(150)
        threading.Thread(target=work, daemon=True).start()

    def _draw_selected(self) -> None:
        cases = self._selected()
        if not cases:
            return
        self.eye_cases = cases
        self._draw_eyes()
        self.tabs.setCurrentIndex(2)

    def _draw_eyes(self, *_args) -> None:
        """Lay the eyes out as in the table: space across, length down."""
        page = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(page)
        self.eye_views, self.eye_queue = {}, []
        if self.eye_cases:
            v_range = voltage_range(self.results)
            spaces = sorted({s for s, _ in self.eye_cases})
            lengths = sorted({l for _, l in self.eye_cases})
            pick = self.eye_lane.currentIndex() - 1
            for case in sorted(self.eye_cases, key=lambda c: (c[1], c[0])):
                r = self.results[case]
                lane = pick if pick >= 0 else r.lane
                title = f"{case[0]:g} µm, {case[1]:g} mm\nDQ{lane}: {r.lane_ew_ps[lane]:.1f} ps"
                if r.vref == r.vref:
                    title += f" at {r.vref:.3f} V"
                view = EyeView(title, v_range)
                view.setToolTip(title)
                grid.addWidget(view, lengths.index(case[1]), spaces.index(case[0]))
                self.eye_views[case] = view
                self.eye_queue.append((case, lane))
        self.eye_area.setWidget(page)
        self.eye_timer.start()

    def _draw_next(self) -> None:
        if not self.eye_queue:
            self.eye_timer.stop()
            return
        case, lane = self.eye_queue.pop(0)
        view, stored = self.eye_views[case], load_waves(self.result_cfg, case)
        if stored is None:
            view.note = "no stored waveform"
            view.update()
            return
        # about 1.6 image pixels per screen pixel: sharp, and smooth when scaled down
        cols = min(max(int(view.width() * 1.6), 400), 1600)
        rows = min(max(int(view.height() * 1.6), 300), 1000)
        view.show_picture(picture(self.result_cfg, self.results[case], stored[0], stored[1], lane, cols, rows),
                          self.result_cfg.eye_height_mv)

    def _report(self) -> None:
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(self.report_path))

    def closeEvent(self, event) -> None:
        if self.thread is not None:
            self.runner.stop()
            self.thread.join(5)
        event.accept()


def main(argv=None) -> int:
    args = sys.argv if argv is None else argv
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(args)
    win = MainWindow()
    for path in args[1:]:
        win.load_file(path)
    win.show()
    return app.exec_() if hasattr(app, "exec_") else app.exec()
