#  This file is part of the Calibre-Web (https://github.com/janeczku/calibre-web)
#    Copyright (C) 2022 OzzieIsaacs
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

from markupsafe import escape

from flask import Blueprint, jsonify, request
from flask_login import login_required, current_user
from flask_babel import gettext as _
from flask_babel import format_datetime
from babel.units import format_unit

from . import logger, task_monitor
from .tasks import maintenance_history
from .render_template import render_title_template
from .services.worker import WorkerThread, STAT_WAITING, STAT_FAIL, STAT_STARTED, STAT_FINISH_SUCCESS, STAT_ENDED, \
    STAT_CANCELLED

tasks = Blueprint('tasks', __name__)

log = logger.create()


@tasks.route("/ajax/emailstat")
@login_required
def get_email_status_json():
    tasks = WorkerThread.get_instance().tasks
    return jsonify(render_task_status(tasks))


@tasks.route("/tasks")
@login_required
def get_tasks_status():
    return render_title_template('tasks.html', title=_(u"Tasks"), page="tasks")


@tasks.route("/ajax/task-monitor")
@login_required
def monitor():
    worker = WorkerThread.get_instance()
    live = request.args.get("live") == "1"
    admin = current_user.role_admin()
    rows, activities = [], []
    for item in reversed(worker.tasks):
        if not task_monitor.visible(item, current_user):
            continue
        if live and item.task.state not in task_monitor.ACTIVE:
            continue
        row = task_monitor.snapshot(item)
        row["cancellable"] &= bool(admin)
        (activities if item.task.activity else rows).append(row)
    history = []
    if not live and request.args.get("recent") != "1":
        by_id = {r["id"]: r for r in task_monitor.history(current_user)}
        for row in rows:
            if row["state"] in task_monitor.ACTIVE:
                by_id.pop(row["id"], None)
            else:
                by_id[row["id"]] = row
        history = sorted(by_id.values(), key=lambda r: r.get("ended_at") or r.get("added_at") or "", reverse=True)
    data = dict(tasks=rows, history=history, activities=activities, worker_alive=worker.is_alive(),
                daily=maintenance_history.history(*task_monitor.scope()) if admin else [])
    if admin and request.args.get("maintenance") == "1":
        from . import config
        from scripts import maintenance_events as events
        from .tasks.maintenance_controls import controls
        scope = task_monitor.scope()
        jobs = data["maintenance"] = {job: events.recent(*scope, job) for job in ("daily", "tags", "retry")}
        data["controls"] = controls(scope, jobs)
        data["schedule"] = {
            "daily": events.schedule_status(jobs["daily"], config.schedule_start_time, 0,
                                            grace=config.schedule_duration)
            if getattr(config, "schedule_auto_maintenance", False) else "disabled",
            # shortcut: the companion launchd job has a fixed local slot until configurable scheduling.
            "tags": events.schedule_status(jobs["tags"], 5, 30)
        }
    if admin and live:
        from . import config, search_breaker, search_cache
        data["search_cache"] = search_cache.stats()
        data["search_breakers"] = search_breaker.snapshot(config)
    response = jsonify(data)
    response.headers["Cache-Control"] = "private, no-store"
    return response


# helper function to apply localize status information in tasklist entries
def render_task_status(tasklist):
    rendered_tasklist = list()
    for item in tasklist:
        user, task = item.user, item.task
        if task_monitor.visible(item, current_user):
            ret = {}
            if task.start_time:
                ret['starttime'] = format_datetime(task.start_time, format='short')
                ret['runtime'] = format_runtime(task.runtime)

            # localize the task status
            if isinstance(task.stat, int):
                if task.stat == STAT_WAITING:
                    ret['status'] = _(u'Waiting')
                elif task.stat == STAT_FAIL:
                    ret['status'] = _(u'Failed')
                elif task.stat == STAT_STARTED:
                    ret['status'] = _(u'Started')
                elif task.stat == STAT_FINISH_SUCCESS:
                    ret['status'] = _(u'Finished')
                elif task.stat == STAT_ENDED:
                    ret['status'] = _(u'Ended')
                elif task.stat == STAT_CANCELLED:
                    ret['status'] = _(u'Cancelled')
                else:
                    ret['status'] = _(u'Unknown Status')

            ret['taskMessage'] = "{}: {}".format(task.name, task.message) if task.message else task.name
            progress = task_monitor.percent(task, task.tracker.snapshot(False))
            ret['progress'] = "{} %".format(int(progress)) if progress is not None else "—"
            ret['user'] = escape(user)  # prevent xss

            # Hidden fields
            ret['task_id'] = task.id
            ret['stat'] = task.stat
            ret['is_cancellable'] = task.stat in (STAT_WAITING, STAT_STARTED) and task.is_cancellable

            rendered_tasklist.append(ret)

    return rendered_tasklist


# helper function for displaying the runtime of tasks
def format_runtime(runtime):
    if runtime.total_seconds() < 1:
        return "{} ms".format(runtime.microseconds // 1000)
    if runtime.total_seconds() < 60:
        return "{:.2f}s".format(runtime.total_seconds())
    ret_val = ""
    if runtime.days:
        ret_val = format_unit(runtime.days, 'duration-day', length="long") + ', '
    minutes, seconds = divmod(runtime.seconds, 60)
    hours, minutes = divmod(minutes, 60)
    # ToDo: locale.number_symbols._data['timeSeparator'] -> localize time separator ?
    if hours:
        ret_val += '{:d}:{:02d}:{:02d}s'.format(hours, minutes, seconds)
    elif minutes:
        ret_val += '{:2d}:{:02d}s'.format(minutes, seconds)
    else:
        ret_val += '{:2d}s'.format(seconds)
    return ret_val
