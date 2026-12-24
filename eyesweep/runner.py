"""Write the decks, run them a few at a time, read each one as it finishes.

As in chanxt's TDR: the run command may be a submitter that returns at once,
so its exit is not the end of the simulation.  A case is finished when every
probe reaches the end of the ``.tran`` and its files have stopped changing.
An "ended" line without that data may only mean that the data is late (queues,
network disks), so a case is given up only after a quiet time, is still watched
after that, and its files are read, not deleted, by the next run.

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


class Kind:
    """What one kind of run writes and must get back; every case has a folder per kind."""

    def __init__(self, folder: str, deck: Callable, probes: Callable, stop: Callable, step: Callable) -> None:
        self.sub, self.deck, self.probes, self.stop, self.step = folder, deck, probes, stop, step

    def folder(self, cfg: Config, case: Case) -> str:
        return os.path.join(case_dir(cfg, *case), self.sub) if self.sub else case_dir(cfg, *case)


EYE = Kind("", deck_text, lambda cfg: [f"out{i}" for i in range(1, cfg.lanes + 1)], stop_time,
           lambda cfg, length: cfg.ui / cfg.samples_per_ui)


def load_waves(cfg: Config, case: Case, kind: Kind = EYE) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """The stored waveforms, if they belong to the deck these settings give."""
    try:
        with np.load(os.path.join(kind.folder(cfg, case), NPZ)) as z:
            if str(z["deck"]) == _hash(kind.deck(cfg, *case)):
                return z["time"], z["volts"]
    except (OSError, KeyError, ValueError, EOFError):
        pass
    return None


def read_outputs(cfg: Config, case: Case, kind: Kind = EYE) -> Tuple[Optional[Tuple[np.ndarray, np.ndarray]], str]:
    """(waveforms, "") or (None, what is missing)."""
    probes = kind.probes(cfg)
    end = kind.stop(cfg, case[1]) - 2 * kind.step(cfg, case[1])
    why, found = "no .print table found", {}
    for path in waves.candidate_outputs(kind.folder(cfg, case)):  # probes may be spread over .pt0, .pt1 ...
        cols, name = waves.scan_file(path).cols, os.path.basename(path)
        for p in probes:
            if p in found or p not in cols:
                continue
            if cols[p][0][-1] < end:
                why = f"{name} stops at {cols[p][0][-1] * 1e9:.4g} ns"
            elif not np.isfinite(cols[p][1]).all():
                why = f"{name} holds values that are not numbers"
            else:
                found[p] = cols[p]
        if len(found) == len(probes):
            t = found[probes[0]][0]
            return (t, np.stack([np.interp(t, *found[p]) for p in probes], axis=1).astype(np.float32)), ""
    if found and why.startswith("no "):
        why = f"only {len(found)} of {len(probes)} outputs found"
    return None, why


def deck_changes(cfg: Config, case: Case, kind: Kind = EYE) -> str:
    """"" if the deck in the case's folder is the one these settings give, else what differs."""
    folder = kind.folder(cfg, case)
    try:
        with open(os.path.join(folder, DECK), encoding="utf-8") as fh:
            old = fh.read()
    except OSError:
        return f"not run yet in {cfg.out_dir}"
    new = kind.deck(cfg, *case)
    if old == new:
        return ""
    for a, b in zip(old.splitlines(), new.splitlines()):
        if a != b:
            return f"run with other settings: '{a[:70]}' there, '{b[:70]}' now"
    return "run with other settings"


class _Job:
    def __init__(self, case: Case, proc, started: float) -> None:
        self.case, self.proc, self.started = case, proc, started
        self.signature: tuple = ()
        self.read: tuple = ()  # the signature last parsed
        self.why = "no output yet"
        self.changed = started  # when the files last changed
        self.ended = 0.0  # when the end of the run was first seen


class Runner:
    """``on_case(case, state, text, result)`` and ``log(text)`` are called from :meth:`run`'s thread."""

    KIND = EYE
    POLL_S = 2.0
    GRACE_S = 120.0  # quiet time after "completed" before the missing data is called a failure
    FAIL_S = 20.0  # the same after "aborted" or a failed run command

    def __init__(self, cfg: Config, on_case: Callable, log: Callable = print, force: bool = False,
                 simulate: bool = True) -> None:
        self.cfg, self.on_case, self.log = cfg, on_case, log
        self.force, self.simulate = force, simulate
        self.results: Dict[Case, CaseResult] = {}
        self.problem = ""  # why nothing could be started
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def run(self) -> Dict[Case, CaseResult]:
        queue: List[Case] = []
        for case in self.cfg.cases():
            if self._stop.is_set():
                break
            stored = None if self.force and self.simulate else load_waves(self.cfg, case, self.KIND)
            if stored is not None:
                self._evaluate(case, stored, "stored")
            elif self.simulate:
                if not self.force and not deck_changes(self.cfg, case, self.KIND):  # a run that ended after we left
                    got, _ = read_outputs(self.cfg, case, self.KIND)
                    if got is not None:
                        self._store(case, got)
                        self._evaluate(case, got, "done")
                        continue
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
        given_up: List[_Job] = []
        try:
            while (queue or jobs) and not self._stop.is_set():
                while queue and len(jobs) < self.cfg.parallel:
                    job = self._launch(queue.pop(0))
                    if job:
                        jobs.append(job)
                given_up = [j for j in given_up if self.stopped or not self._arrived(j)]
                ended = [j for j in jobs if not self.stopped and self._finished(j)]
                jobs = [j for j in jobs if j not in ended]
                given_up += [j for j in ended if j.case not in self.results]
                if jobs:
                    self._stop.wait(self.POLL_S)
            for job in given_up:  # one last look
                if not self.stopped:
                    self._arrived(job, last=True)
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
        changes = deck_changes(self.cfg, case, self.KIND)
        if changes:
            self.on_case(case, "missing", changes, None)
            return
        got, why = read_outputs(self.cfg, case, self.KIND)
        if got is None:
            self.on_case(case, "missing", why, None)
        else:
            self._store(case, got)
            self._evaluate(case, got, "done")

    def _launch(self, case: Case) -> Optional[_Job]:
        cfg, folder = self.cfg, self.KIND.folder(self.cfg, case)
        try:
            os.makedirs(folder, exist_ok=True)
            for name in os.listdir(folder):  # results of an older deck must not be read as new
                if _OURS.match(name) and os.path.isfile(os.path.join(folder, name)):
                    os.remove(os.path.join(folder, name))
            path = os.path.join(folder, DECK)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self.KIND.deck(cfg, *case))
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

    def _arrived(self, job: _Job, last: bool = False) -> bool:
        """Read the case once its data is complete and its files hold still."""
        sig = []
        for path in waves.candidate_outputs(self.KIND.folder(self.cfg, job.case)):
            try:
                st = os.stat(path)
                sig.append((path, st.st_size, st.st_mtime))
            except OSError:
                continue
        signature = tuple(sig)
        if signature != job.signature:
            job.signature, job.changed = signature, time.time()
            if not last:
                return False
        if not signature or signature == job.read:
            return False
        job.read = signature
        got, job.why = read_outputs(self.cfg, job.case, self.KIND)
        if got is None:
            return False
        self._store(job.case, got)
        self._evaluate(job.case, got, "done")
        return True

    def _finished(self, job: _Job) -> bool:
        cfg, now = self.cfg, time.time()
        if self._arrived(job):
            return True
        marks = []
        for path in waves.candidate_outputs(self.KIND.folder(cfg, job.case)):
            try:
                marks.append(waves.end_mark(path))
            except OSError:
                continue
        code = job.proc.poll()
        crashed = code not in (None, 0)
        # while the command started here still runs, no line in a log means the end
        if code is not None and ("failed" in marks or "ok" in marks or crashed):
            job.ended = job.ended or now
            wait = self.FAIL_S if "failed" in marks or crashed else self.GRACE_S
            if now - max(job.ended, job.changed) > wait:
                how = f"the run command exited with {code}" if crashed else "the run ended"
                self._fail(job, f"{how}, {job.why}")
                return True
        if cfg.timeout_min and now - job.started > cfg.timeout_min * 60:
            self._kill(job)
            self._fail(job, f"no result after {cfg.timeout_min:g} min, {job.why}")
            return True
        return False

    def _fail(self, job: _Job, why: str) -> None:
        line = waves.error_line(self.KIND.folder(self.cfg, job.case))
        text = f"{why}: {line}" if line else why
        self.log(f"{case_name(*job.case)}: FAILED - {text}")
        self.on_case(job.case, "failed", text, None)

    def _store(self, case: Case, got) -> None:
        path = os.path.join(self.KIND.folder(self.cfg, case), NPZ)
        np.savez_compressed(path + ".tmp.npz", time=got[0], volts=got[1],
                            deck=_hash(self.KIND.deck(self.cfg, *case)))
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
