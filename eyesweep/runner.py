"""Write the decks, run them a few at a time, read each one as it finishes.

As in chanxt's TDR: the run command may be a submitter that returns at once,
so its exit is not the end of the simulation.  A case is finished when every
probe reaches the end of the ``.tran`` and its files have stopped changing.

A case whose deck did not change keeps its waveforms (``waves.npz``), so a new
Vref range, eye height or target only re-reads them, and an interrupted sweep
goes on where it stopped.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

from . import waves
from .config import Config, case_dir, case_name
from .deck import deck_text, stop_time
from .eye import CaseResult, evaluate

Case = Tuple[float, float]
DECK, NPZ = "case.sp", "waves.npz"
_OURS = re.compile(r"^(case\..*|waves\.npz|eyesweep_launcher\.log)$")


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def missing_command(cfg: Config) -> str:
    """Why the run command cannot start, or "" - checked before any old result is removed."""
    name = shlex.split(cfg.command)[0]
    if "{" in name or (os.sep in name and not os.path.isabs(name)) or shutil.which(name):
        return ""
    return (f"the command {name!r} was not found. Start this tool from a terminal where "
            f"'which {name}' prints a path, or put the full path in Command "
            "(a shell alias does not work here)")


def load_waves(cfg: Config, case: Case) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """The stored waveforms, if they belong to the deck these settings give."""
    try:
        with np.load(os.path.join(case_dir(cfg, *case), NPZ)) as z:
            if str(z["deck"]) == _hash(deck_text(cfg, *case)):
                return z["time"], z["volts"]
    except (OSError, KeyError, ValueError, EOFError):
        pass
    return None


def read_outputs(cfg: Config, case: Case) -> Tuple[Optional[Tuple[np.ndarray, np.ndarray]], str]:
    """(waveforms, "") or (None, what is missing)."""
    probes = [f"out{i}" for i in range(1, cfg.lanes + 1)]
    end = stop_time(cfg, case[1]) - 2 * cfg.ui / cfg.samples_per_ui
    why = "no .print table found"
    for path in waves.candidate_outputs(case_dir(cfg, *case)):
        cols = waves.scan_file(path).cols
        have = [p for p in probes if p in cols]
        if not have:
            continue
        short = [p for p in have if cols[p][0][-1] < end]
        if len(have) < len(probes):
            why = f"{len(have)} of {len(probes)} outputs in {os.path.basename(path)}"
        elif short:
            why = f"{os.path.basename(path)} stops at {cols[short[0]][0][-1] * 1e9:.4g} ns"
        else:
            t = cols[probes[0]][0]
            volts = np.stack([np.interp(t, *cols[p]) for p in probes], axis=1)
            if not np.isfinite(volts).all():
                why = f"{os.path.basename(path)} holds values that are not numbers"
                continue
            return (t, volts.astype(np.float32)), ""
    return None, why


class _Job:
    def __init__(self, case: Case, proc, started: float) -> None:
        self.case, self.proc, self.started = case, proc, started
        self.signature: tuple = ()
        self.read: tuple = ()  # the signature last parsed
        self.why = "no output yet"
        self.ended = 0.0  # when the end of the run was first seen


class Runner:
    """``on_case(case, state, text, result)`` and ``log(text)`` are called from :meth:`run`'s thread."""

    POLL_S = 2.0
    GRACE_S = 30.0  # files may show up late (network disks) after the run ended

    def __init__(self, cfg: Config, on_case: Callable, log: Callable = print, force: bool = False,
                 simulate: bool = True) -> None:
        self.cfg, self.on_case, self.log = cfg, on_case, log
        self.force, self.simulate = force, simulate
        self.results: Dict[Case, CaseResult] = {}
        self.problem = ""  # why nothing could be started
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> Dict[Case, CaseResult]:
        queue: List[Case] = []
        for case in self.cfg.cases():
            if self._stop.is_set():
                break
            stored = None if self.force and self.simulate else load_waves(self.cfg, case)
            if stored is not None:
                self._evaluate(case, stored, "stored")
            elif self.simulate:
                queue.append(case)
                self.on_case(case, "queued", "", None)
            else:
                self._collect(case)
        self.problem = missing_command(self.cfg) if queue else ""
        if self.problem:
            self.log(f"{len(queue)} case(s) not run: {self.problem}")
            for case in queue:
                self.on_case(case, "failed", self.problem, None)
            return self.results
        if queue and not self._stop.is_set():
            self.log(f"{len(queue)} case(s) to simulate, {len(self.results)} already there")
        jobs: List[_Job] = []
        try:
            while (queue or jobs) and not self._stop.is_set():
                while queue and len(jobs) < self.cfg.parallel:
                    job = self._launch(queue.pop(0))
                    if job:
                        jobs.append(job)
                jobs = [j for j in jobs if not self._finished(j)]
                if jobs:
                    self._stop.wait(self.POLL_S)
        finally:
            for job in jobs:
                self._kill(job)
                self.on_case(job.case, "stopped", "", None)
            for case in queue:
                self.on_case(case, "stopped", "", None)
        return self.results

    # ------------------------------------------------------------------
    def _collect(self, case: Case) -> None:
        """Read an earlier run's files without starting anything."""
        folder = case_dir(self.cfg, *case)
        try:
            with open(os.path.join(folder, DECK), encoding="utf-8") as fh:
                same = fh.read() == deck_text(self.cfg, *case)
        except OSError:
            self.on_case(case, "missing", "not run yet", None)
            return
        if not same:
            self.on_case(case, "missing", "the deck there was made with other settings", None)
            return
        got, why = read_outputs(self.cfg, case)
        if got is None:
            self.on_case(case, "missing", why, None)
        else:
            self._store(case, got)
            self._evaluate(case, got, "done")

    def _launch(self, case: Case) -> Optional[_Job]:
        cfg, folder = self.cfg, case_dir(self.cfg, *case)
        try:
            os.makedirs(folder, exist_ok=True)
            for name in os.listdir(folder):  # results of an older deck must not be read as new
                if _OURS.match(name) and os.path.isfile(os.path.join(folder, name)):
                    os.remove(os.path.join(folder, name))
            path = os.path.join(folder, DECK)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(deck_text(cfg, *case))
            argv = [a.format(deck=DECK, deck_abs=path, base="case", dir=folder, cpu=cfg.cpu)
                    for a in shlex.split(cfg.command)]
            with open(os.path.join(folder, waves.LAUNCHER_LOG), "wb") as out:
                proc = subprocess.Popen(argv, cwd=folder, stdout=out, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            self.on_case(case, "failed", f"could not start: {exc}", None)
            return None
        self.log(f"{case_name(*case)}: {' '.join(argv)}")
        self.on_case(case, "running", "", None)
        return _Job(case, proc, time.time())

    def _finished(self, job: _Job) -> bool:
        cfg, folder, now = self.cfg, case_dir(self.cfg, *job.case), time.time()
        sig, marks = [], []
        for path in waves.candidate_outputs(folder):
            try:
                st = os.stat(path)
                sig.append((path, st.st_size, st.st_mtime))
                marks.append(waves.end_mark(path))
            except OSError:
                continue
        signature = tuple(sig)
        still = bool(signature) and signature == job.signature
        job.signature = signature
        if still and signature != job.read:
            job.read = signature
            got, job.why = read_outputs(cfg, job.case)
            if got is not None:
                self._store(job.case, got)
                self._evaluate(job.case, got, "done")
                return True
        code = job.proc.poll()
        crashed = code not in (None, 0)
        if "failed" in marks or "ok" in marks or crashed:
            job.ended = job.ended or now
            if now - job.ended > self.GRACE_S or (crashed and still) or ("failed" in marks and still):
                how = f"the run command exited with {code}" if crashed else "the run ended"
                self._fail(job, f"{how}, {job.why}")
                return True
        if cfg.timeout_min and now - job.started > cfg.timeout_min * 60:
            self._kill(job)
            self._fail(job, f"no result after {cfg.timeout_min:g} min, {job.why}")
            return True
        return False

    def _fail(self, job: _Job, why: str) -> None:
        line = waves.error_line(case_dir(self.cfg, *job.case))
        text = f"{why}: {line}" if line else why
        self.log(f"{case_name(*job.case)}: FAILED - {text}")
        self.on_case(job.case, "failed", text, None)

    def _store(self, case: Case, got) -> None:
        path = os.path.join(case_dir(self.cfg, *case), NPZ)
        np.savez_compressed(path + ".tmp.npz", time=got[0], volts=got[1],
                            deck=_hash(deck_text(self.cfg, *case)))
        os.replace(path + ".tmp.npz", path)

    def _evaluate(self, case: Case, got, state: str) -> None:
        res = evaluate(self.cfg, case[0], case[1], *got)
        self.results[case] = res
        note = "best Vref is at the edge of the sweep" if res.at_edge else ""
        self.log(f"{case_name(*case)}: min EW {res.ew_ps:.1f} ps, Vref {res.vref:.3f} V, DQ{res.lane}"
                 + (f" - {note}" if note else ""))
        self.on_case(case, state, note, res)

    @staticmethod
    def _kill(job: _Job) -> None:
        """Only the command started here; a job it submitted elsewhere runs on."""
        if job.proc.poll() is None:
            try:
                os.killpg(job.proc.pid, signal.SIGTERM)
            except (OSError, AttributeError):
                job.proc.terminate()
