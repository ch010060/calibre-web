# -*- coding: utf-8 -*-

#  This file is part of the Calibre-Web (https://github.com/janeczku/calibre-web)
#    Copyright (C) 2020 pwr
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with this program. If not, see <http://www.gnu.org/licenses/>.

import threading
import abc
import uuid
import time

try:
    import queue
except ImportError:
    import Queue as queue
from datetime import datetime, timedelta
from collections import namedtuple

from cps import logger, task_monitor
from cps.task_progress import Progress

log = logger.create()

# task 'status' consts
STAT_WAITING = 0
STAT_FAIL = 1
STAT_STARTED = 2
STAT_FINISH_SUCCESS = 3
STAT_ENDED = 4
STAT_CANCELLED = 5

# Only retain this many tasks in dequeued list
TASK_CLEANUP_TRIGGER = 20

QueuedTask = namedtuple('QueuedTask', 'num, user, added, task, hidden')


def _get_main_thread():
    for t in threading.enumerate():
        if t.__class__.__name__ == '_MainThread':
            return t
    raise Exception("main thread not found?!")


class ImprovedQueue(queue.Queue):
    def to_list(self):
        """
        Returns a copy of all items in the queue without removing them.
        """

        with self.mutex:
            return list(self.queue)


# Class for all worker tasks in the background
class WorkerThread(threading.Thread):
    _instance = None
    _creation_lock = threading.Lock()

    @classmethod
    def get_instance(cls):
        with cls._creation_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def __init__(self):
        threading.Thread.__init__(self)

        self.dequeued = list()

        self.doLock = threading.RLock()
        self.queue = ImprovedQueue()
        self.num = 0
        self.start()

    @classmethod
    def add(cls, user, task, hidden=False):
        ins = cls.get_instance()
        username = user if user is not None else 'System'
        log.debug("Add Task for user: {} - {}".format(username, task))
        task.system = user is None
        task_monitor.bind(task, username)
        with ins.doLock:
            ins.num += 1
            task.queued_tick = time.monotonic()
            item = QueuedTask(ins.num, username, datetime.now(), task, hidden)
            if task.activity:
                # Events have already happened. They need no worker time.
                ins.dequeued.append(item)
                ins.cleanup_tasks()
            else:
                ins.queue.put(item)

    @property
    def tasks(self):
        with self.doLock:
            tasks = self.queue.to_list() + self.dequeued
            return sorted(tasks, key=lambda x: x.num)

    def cleanup_tasks(self):
        with self.doLock:
            # Keep separate windows for activity and jobs. A cancelled task may
            # have never started, so timestamps are not a reliable sort key.
            keep = []
            counts = {True: 0, False: 0}
            for item in sorted(self.dequeued, key=lambda entry: entry.num, reverse=True):
                if item.task.dead and item.task.end_time is not None:
                    group = item.task.activity
                    counts[group] += 1
                    if counts[group] > TASK_CLEANUP_TRIGGER:
                        continue
                keep.append(item)
            self.dequeued = keep[::-1]

    # Main thread loop starting the different tasks
    def run(self):
        main_thread = _get_main_thread()
        while main_thread.is_alive():
            try:
                # this blocks until something is available. This can cause issues when the main thread dies - this
                # thread will remain alive. We implement a timeout to unblock every second which allows us to check if
                # the main thread is still alive.
                # We don't use a daemon here because we don't want the tasks to just be abruptly halted, leading to
                # possible file / database corruption
                item = self.queue.get(timeout=1)
            except queue.Empty:
                continue

            with self.doLock:
                # add to list so that in-progress tasks show up
                self.dequeued.append(item)

            try:
                item.task.start(self, queued_item=item)
            except Exception as ex:
                log.error_or_exception(ex)
            finally:
                task_monitor.record(item)
                self.queue.task_done()
                try:
                    with self.doLock:
                        if (item.task.self_cleanup or item.hidden) and item in self.dequeued:
                            self.dequeued.remove(item)
                        if len(self.dequeued) > TASK_CLEANUP_TRIGGER:
                            self.cleanup_tasks()
                except Exception as ex:
                    log.error_or_exception(ex)

    def end_task(self, task_id):
        for item in self.tasks:
            task = item.task
            if str(task.id) != str(task_id):
                continue
            with task.lifecycle:
                if task.stat not in (STAT_WAITING, STAT_STARTED) or not task.is_cancellable:
                    return False
                if task.stat == STAT_WAITING:
                    task.end_time = datetime.now()
                    task.end_tick = time.monotonic()
                    task.stat = STAT_CANCELLED
                else:
                    task.stat = STAT_ENDED
                return True
        return False


class CalibreTask:
    __metaclass__ = abc.ABCMeta

    def __init__(self, message):
        self.lifecycle = threading.RLock()
        self.tracker = Progress()
        self.queued_tick = self.start_tick = self.end_tick = None
        self.scope = self.account = None
        self.on_scope_change = None
        self.system = False
        self._progress = 0
        self.stat = STAT_WAITING
        self.error = None
        self.start_time = None
        self.end_time = None
        self.message = message
        self.id = uuid.uuid4()
        self.self_cleanup = False
        self._scheduled = False

    @abc.abstractmethod
    def run(self, worker_thread):
        """The main entry-point for this task"""
        raise NotImplementedError

    @abc.abstractmethod
    def name(self):
        """Provides the caller some human-readable name for this class"""
        raise NotImplementedError

    @abc.abstractmethod
    def is_cancellable(self):
        """Does this task gracefully handle being cancelled (STAT_ENDED, STAT_CANCELLED)?"""
        raise NotImplementedError

    def start(self, *args, queued_item=None):
        with self.lifecycle:
            if self.stat != STAT_WAITING:
                return
            self.start_time = datetime.now()
            self.start_tick = time.monotonic()
            self.stat = STAT_STARTED
        token = self.tracker.enter()
        try:
            # An operator can change the active library while this job is queued.
            # Reject stale work, including approvals, before consulting live settings.
            if self.scope is not None and self.scope != task_monitor.scope():
                self._handleError("Library changed while queued")
                if self.on_scope_change is not None:
                    self.on_scope_change(self)
                return
            if queued_item is not None:
                task_monitor.record(queued_item, starting=True)
            self.run(*args)
        except Exception as ex:
            self._handleError(str(ex))
            log.error_or_exception(ex)
        finally:
            with self.lifecycle:
                if self.stat == STAT_STARTED:
                    self._handleError("Task exited without a result")
                self.end_time = datetime.now()
                self.end_tick = time.monotonic()
                self.tracker.finish(token, self.state)

    @property
    def activity(self):
        return type(self).__name__ in ("TaskRead", "TaskUpload")

    @property
    def state(self):
        if self.stat == STAT_ENDED:
            return "stopped" if self.end_time else "stopping"
        if self.stat == STAT_FAIL:
            return "partial" if self.tracker.partial else "failed"
        if self.stat == STAT_FINISH_SUCCESS:
            return "skipped" if self.tracker.skipped else "done"
        return {STAT_CANCELLED: "cancelled", STAT_WAITING: "queued", STAT_STARTED: "running"}.get(self.stat, "unknown")

    @property
    def stat(self):
        return self._stat

    @stat.setter
    def stat(self, x):
        self._stat = x

    @property
    def progress(self):
        return self._progress

    @progress.setter
    def progress(self, x):
        if not 0 <= x <= 1:
            raise ValueError("Task progress should within [0, 1] range")
        self._progress = x

    @property
    def error(self):
        return self._error

    @error.setter
    def error(self, x):
        self._error = x

    @property
    def runtime(self):
        if self.start_tick is not None:
            return timedelta(seconds=(self.end_tick or time.monotonic()) - self.start_tick)
        if self.start_time is None:
            return timedelta()
        return (self.end_time or datetime.now()) - self.start_time

    @property
    def dead(self):
        """Determines whether or not this task can be garbage collected

        We have a separate dictating this because there may be certain tasks that want to override this
        """
        # By default, we're good to clean a task if it's "Done"
        return self.stat in (STAT_FINISH_SUCCESS, STAT_FAIL, STAT_ENDED, STAT_CANCELLED)

    @property
    def self_cleanup(self):
        return self._self_cleanup

    @self_cleanup.setter
    def self_cleanup(self, is_self_cleanup):
        self._self_cleanup = is_self_cleanup

    @property
    def scheduled(self):
        return self._scheduled

    @scheduled.setter
    def scheduled(self, is_scheduled):
        self._scheduled = is_scheduled

    def _handleError(self, error_message):
        with self.lifecycle:
            if self.stat not in (STAT_ENDED, STAT_CANCELLED) and self.end_time is None:
                self.stat = STAT_FAIL
                self.error = error_message

    def _handleSuccess(self):
        with self.lifecycle:
            if self.stat not in (STAT_FAIL, STAT_ENDED, STAT_CANCELLED):
                self.stat = STAT_FINISH_SUCCESS
                self.progress = 1
