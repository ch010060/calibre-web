"""In-process telemetry shared by a queued task and its synchronous children."""
from contextvars import ContextVar
from datetime import datetime
from threading import RLock
from time import monotonic

_current = ContextVar("calibre_task_progress", default=None)


def report(label, done=None, total=None, unit=None, **counts):
    tracker = _current.get()
    if tracker is not None:
        tracker.update(label, done, total, unit, counts)


def phase(name, state="running"):
    tracker = _current.get()
    if tracker is not None:
        tracker.phase(name, state)


def partial():
    tracker = _current.get()
    if tracker is not None:
        tracker.partial = True


def skipped():
    tracker = _current.get()
    if tracker is not None:
        tracker.skipped = True


class Progress:
    def __init__(self):
        self.lock = RLock()
        self.steps = []
        self.partial = self.skipped = False
        self.updated = None
        self.stopped = None
        self._clear()

    def _clear(self):
        self.label = self.done = self.total = self.unit = None
        self.counts = {}
        self.first_time = self.first_done = None
        self.last_time = None
        self.updates = 0
        self.samples = []

    def enter(self):
        if _current.get() is None:
            return _current.set(self)
        return None

    def finish(self, token, state):
        if token is None:
            return
        _current.reset(token)
        with self.lock:
            self.stopped = monotonic()
            self._close_step(state)

    def _close_step(self, state):
        if self.steps and self.steps[-1]["state"] == "running":
            step = self.steps[-1]
            step.update(state=state, duration_ms=round((monotonic() - self.step_start) * 1000),
                        counts=self.counts, done=self.done, total=self.total, unit=self.unit,
                        updates=self.updates, samples=self.samples.copy())

    def phase(self, name, state):
        with self.lock:
            if not self.steps or self.steps[-1]["name"] != name:
                self._close_step("done")
                self.step_start = monotonic()
                self.steps.append(dict(name=name, state="running"))
                self._clear()
            if state != "running":
                self._close_step(state)
            self.updated = datetime.now()

    def update(self, label, done, total, unit, counts):
        with self.lock:
            now = monotonic()
            if self.first_done is None or (self.label, self.total, self.unit) != (label, total, unit) or (
                    done is not None and self.done is not None and done < self.done):
                self.first_time, self.first_done = now, done
            self.label, self.done, self.total, self.unit = label, done, total, unit
            self.counts = counts
            self.updates += 1
            self.last_time = now
            self.updated = datetime.now()
            # Retain a few actual intermediate readings for overnight verification.
            if (total and done is not None and 0 < done < total and len(self.samples) < 4
                    and done * 100 >= (10 + 25 * len(self.samples)) * total):
                self.samples.append(dict(label=label, done=done, total=total, unit=unit))

    def snapshot(self, running):
        with self.lock:
            now = self.stopped or monotonic()
            steps = [dict(step) for step in self.steps]
            if steps and steps[-1]["state"] == "running":
                steps[-1]["duration_ms"] = round((now - self.step_start) * 1000)
            eta = None
            if (running and self.total and self.done is not None and self.first_done is not None
                    and self.first_done + 3 <= self.done < self.total and now - self.last_time < 5
                    and self.last_time - self.first_time >= 3):
                eta = round((self.total - self.done) * (self.last_time - self.first_time)
                            / (self.done - self.first_done) * 1000)
            return dict(label=self.label, done=self.done, total=self.total, unit=self.unit, counts=self.counts,
                        steps=steps, eta_ms=eta, updates=self.updates, samples=self.samples.copy())
