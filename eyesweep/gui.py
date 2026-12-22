"""The window: settings on the left, cases / matrix / eye on the right."""

from __future__ import annotations

import os
import queue
import sys
import threading
import traceback
from dataclasses import replace

from .config import COMMANDS, PATTERNS, PLANES, Config
from .deck import deck_text
from .eye import picture
from .pattern import slots
from .qtcompat import QtCore, QtGui, QtWidgets
from .report import METRICS, passes, ramp_colour, rgba, write_csv, write_html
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
    ("Section 1: fan-out, IN side (fixed)", (
        ("w1_um", "Width (µm)", ""), ("s1_um", "Space (µm)", ""), ("l1_mm", "Length (mm)", ""),
    )),
    ("Section 2: OUT side (sweep)", (
        ("w2_um", "Width (µm)", ""),
        ("s2_um", "Space sweep (µm)", "start:stop:step, or a list such as 5, 8, 12, or both"),
        ("l2_mm", "Length sweep (mm)", "start:stop:step, or a list such as 5, 10, 40, or both"),
    )),
    ("Signal", (
        ("data_rate_mtps", "Data rate (MT/s)", ""),
        ("vddq", "VDDQ (V)", ""),
        ("ramp_ps", "Rise / fall time 0-100 % (ps)", "straight edge from 0 to VDDQ at the source, constant slew rate"),
        ("pattern", "Pattern V", "A (the inverse) and the slots are made from it"),
        ("custom_bits", "Custom bits", "0s and 1s, used when the pattern is custom"),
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
        ("skip_bits", "Bits skipped per slot", "0 = every bit counts; otherwise that many bits after each slot change are left out"),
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
CHOICES = {"pattern": PATTERNS, "planes": PLANES}


class EyeView(QtWidgets.QWidget):
    """Overlay picture with axes, Vref and the measured opening."""

    def __init__(self) -> None:
        super().__init__()
        self.pic, self.title, self.height_mv = None, "", 0.0
        self.setMinimumSize(420, 300)

    def show_picture(self, pic, title: str, height_mv: float) -> None:
        self.pic, self.title, self.height_mv = pic, title, height_mv
        self.update()

    def paintEvent(self, _event) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHints(QtGui.QPainter.Antialiasing | QtGui.QPainter.SmoothPixmapTransform)
        p.fillRect(self.rect(), QtGui.QColor("#ffffff"))
        p.setPen(QtGui.QColor("#191919"))
        p.drawText(12, 20, self.title)
        if self.pic is None:
            p.end()
            return
        pic, box = self.pic, QtCore.QRectF(60, 32, self.width() - 76, self.height() - 76)

        def at(x, v):
            return QtCore.QPointF(box.left() + (x + 1) / 2 * box.width(),
                                  box.bottom() - (v - pic.v_min) / (pic.v_max - pic.v_min) * box.height())

        for i in range(5):
            v, x = pic.v_min + (pic.v_max - pic.v_min) * i / 4, -1 + i / 2
            p.setPen(QtGui.QColor("#dddddd"))
            p.drawLine(at(-1, v), at(1, v))
            p.drawLine(at(x, pic.v_min), at(x, pic.v_max))
            p.setPen(QtGui.QColor("#666666"))
            p.drawText(QtCore.QRectF(0, at(-1, v).y() - 9, 54, 18), Qt.AlignRight | Qt.AlignVCenter, f"{v:.3f}")
            p.drawText(QtCore.QRectF(at(x, 0).x() - 30, box.bottom() + 4, 60, 18), Qt.AlignCenter, f"{x:g}")
        p.drawText(QtCore.QRectF(box.left(), box.bottom() + 22, box.width(), 18), Qt.AlignCenter,
                   "Time (UI), voltage (V)")
        data = rgba(pic).tobytes()
        rows, cols = pic.density.shape
        p.drawImage(box, QtGui.QImage(data, cols, rows, cols * 4, QtGui.QImage.Format_RGBA8888))
        a, b = pic.mask
        if b > a:
            half = self.height_mv / 2000
            p.setPen(QtGui.QPen(QtGui.QColor("#dc3c3d"), 2))
            p.drawRect(QtCore.QRectF(at(a, pic.vref + half), at(b, pic.vref - half)))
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
        lay.addWidget(self.metric)
        self.matrix = QtWidgets.QTableWidget()
        self.matrix.cellClicked.connect(self._matrix_clicked)
        lay.addWidget(self.matrix)
        lay.addWidget(QtWidgets.QLabel("Darker is higher. Click a cell to see its eye. "
                                       "FAIL: below the target. *: best Vref is at the edge of the sweep."))
        self.tabs.addTab(page, "Space x length")

        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        line = QtWidgets.QHBoxLayout()
        self.eye_case, self.eye_lane = QtWidgets.QComboBox(), QtWidgets.QComboBox()
        self.eye_case.setMinimumContentsLength(24)
        self.eye_case.currentIndexChanged.connect(lambda *_: self._select_worst())
        self.eye_lane.currentIndexChanged.connect(self._draw_eye)
        for w in (QtWidgets.QLabel("Case"), self.eye_case, QtWidgets.QLabel("Lane"), self.eye_lane):
            line.addWidget(w)
        line.addStretch(1)
        lay.addLayout(line)
        self.eye = EyeView()
        lay.addWidget(self.eye, 1)
        self.tabs.addTab(page, "Eye")

        self.pattern = QtWidgets.QPlainTextEdit()
        self.pattern.setReadOnly(True)
        self.pattern.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        self.tabs.addTab(self.pattern, "Pattern")
        col.addWidget(self.tabs, 1)
        return right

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

    def _refresh(self, *_args) -> None:
        if not hasattr(self, "info") or len(self.fields) < sum(len(r) for _, r in FORM):
            return
        self.fields["custom_bits"].setEnabled(self.fields["pattern"].currentText() == "custom")
        try:
            cfg = self.config()
            problems = cfg.problems()
        except ValueError as exc:
            problems = str(exc).splitlines()
        if problems:
            self.info.setText("Check: " + "; ".join(problems))
            return
        level = cfg.voh
        text = (f"{len(cfg.spaces())} spaces x {len(cfg.lengths())} lengths = {len(cfg.cases())} runs. "
                f"UI {cfg.ui * 1e12:.4g} ps. Source slew rate {cfg.vddq / cfg.ramp_ps * 1e3:.4g} V/ns. DC high level at OUT about {level:.3f} V (middle {level / 2:.3f} V).")
        if not cfg.vref_start <= level / 2 <= cfg.vref_stop:
            text += " The middle of the swing is outside the Vref sweep."
        self.info.setText(text)
        rows = slots(cfg.lanes)
        self.pattern.setPlainText(
            "One slot (T) is the whole pattern V; A is its inverse.\n\n"
            + "       " + " ".join(f"T{k}" for k in range(len(rows[0]))) + "\n"
            + "\n".join(f"DQ{i}    " + " ".join(f"{c} " for c in row) for i, row in enumerate(rows)))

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
        self.eye_case.clear()
        self._fill_matrix()
        self.btn_run.setEnabled(False)
        self.btn_read.setEnabled(False)
        self.btn_report.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.events = events = queue.Queue()
        self.runner = Runner(cfg, lambda *a: events.put(("case",) + a), lambda t: events.put(("log", t)),
                             force=self.force.isChecked(), simulate=simulate)
        self.thread = threading.Thread(target=self._work, args=(self.runner, cfg, events), daemon=True)
        self.thread.start()
        self.timer.start()

    @staticmethod
    def _work(runner, cfg, events) -> None:
        """Simulating, reading and writing the report all stay out of the window's thread."""
        report = ""
        try:
            results = runner.run()
            if results:
                write_csv(cfg, results, cfg.work_dir)
                report = os.path.join(os.path.abspath(cfg.work_dir), "report.html")
                write_html(cfg, results, report)
                events.put(("log", f"written: {report}, summary.csv and matrix_*.csv next to it"))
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
            else:
                self.timer.stop()
                problem = self.runner.problem
                self.thread = self.runner = None
                self.report_path = data[0]
                self.btn_run.setEnabled(True)
                self.btn_read.setEnabled(True)
                self.btn_stop.setEnabled(False)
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
        self.eye_case.addItem(f"space {case[0]:g} µm, length {case[1]:g} mm", case)
        return True

    # -- results -------------------------------------------------------
    def _fill_matrix(self, *_args) -> None:
        cfg = self.result_cfg
        if cfg is None:
            return
        key, _title, digits = METRICS[self.metric.currentIndex()]
        spaces, lengths = cfg.spaces(), cfg.lengths()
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

    def _matrix_clicked(self, row: int, col: int) -> None:
        cfg = self.result_cfg
        case = (cfg.spaces()[col], cfg.lengths()[row])
        for i in range(self.eye_case.count()):
            if tuple(self.eye_case.itemData(i)) == case:
                self.eye_case.setCurrentIndex(i)
                self._select_worst()
                self.tabs.setCurrentIndex(2)

    def _select_worst(self) -> None:
        case = self.eye_case.currentData()
        self.eye_lane.blockSignals(True)
        self.eye_lane.clear()
        if case is not None:
            r = self.results[tuple(case)]
            for i, ew in enumerate(r.lane_ew_ps):
                self.eye_lane.addItem(f"DQ{i}: {ew:.1f} ps" + (" (worst)" if i == r.lane else ""))
            self.eye_lane.setCurrentIndex(r.lane)
        self.eye_lane.blockSignals(False)
        self._draw_eye()

    def _draw_eye(self, *_args) -> None:
        case, lane = self.eye_case.currentData(), self.eye_lane.currentIndex()
        if case is None or lane < 0:
            self.eye.show_picture(None, "", 0.0)
            return
        case = tuple(case)
        stored, r = load_waves(self.result_cfg, case), self.results[case]
        if stored is None:
            self.eye.show_picture(None, "the stored waveform is gone", 0.0)
            return
        title = f"DQ{lane} at OUT, space {case[0]:g} µm, length {case[1]:g} mm"
        if r.vref == r.vref:
            title += (f": {r.lane_ew_ps[lane]:.1f} ps at Vref {r.vref:.3f} V "
                      f"± {self.result_cfg.eye_height_mv / 2:g} mV")
        self.eye.show_picture(picture(self.result_cfg, r, stored[0], stored[1], lane), title,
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
