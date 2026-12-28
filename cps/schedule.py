# -*- coding: utf-8 -*-

#   This file is part of the Calibre-Web (https://github.com/janeczku/calibre-web)
#     Copyright (C) 2020 mmonkey
#
#   This program is free software: you can redistribute it and/or modify
#   it under the terms of the GNU General Public License as published by
#   the Free Software Foundation, either version 3 of the License, or
#   (at your option) any later version.
#
#   This program is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#   GNU General Public License for more details.
#
#   You should have received a copy of the GNU General Public License
#   along with this program. If not, see <http://www.gnu.org/licenses/>.

import datetime

from . import config, constants, search_warmup
from .services.background_scheduler import BackgroundScheduler, use_APScheduler
from .tasks.database import TaskReconnectDatabase
from .tasks.daily_maintenance import DailyMaintenance
from .tasks.thumbnail import TaskGenerateCoverThumbnails, TaskGenerateSeriesThumbnails, \
    TaskGenerateContentThumbnails
from .services.worker import WorkerThread
from .tasks.metadata_backup import TaskBackupMetadata
from .tasks.maintenance import TaskDatabaseMaintenance
from .tasks.library_maintenance import CacheMaintenance
from .tasks.search_maintenance import SearchMaintenance

def get_scheduled_tasks(reconnect=True):
    tasks = list()
    if not config.config_use_google_drive and getattr(config, "schedule_daily_paused", False):
        return tasks
    automatic = not config.config_use_google_drive and getattr(config, "schedule_auto_maintenance", False)
    if automatic:
        return [[lambda: DailyMaintenance(config, reconnect=reconnect), 'daily library maintenance', False]]
    elif not config.config_use_google_drive:
        tasks.append([lambda: TaskDatabaseMaintenance(), 'scan missing book references', False])
    # config.schedule_reconnect or
    # Reconnect Calibre database (metadata.db)
    if reconnect:
        tasks.append([lambda: TaskReconnectDatabase(), 'reconnect', False])

    if (not config.config_use_google_drive and config.config_meilisearch_enabled
            and config.config_meilisearch_host and config.schedule_meilisearch_sync):
        tasks.append([lambda: SearchMaintenance(), 'sync Meilisearch index', False])

    # ToDo make configurable. Generate metadata.opf file for each changed book
    if False:
        tasks.append([lambda: TaskBackupMetadata("en"), 'backup metadata', False])

    # Generate all missing book cover thumbnails
    if config.schedule_generate_book_covers:
        tasks.append([lambda: TaskGenerateCoverThumbnails(), 'generate book covers', False])

    # Generate all missing comic page preview thumbnails
    if config.config_content_thumbs_enabled:
        tasks.append([lambda: TaskGenerateContentThumbnails(), 'generate book content thumbnails', False])

    # Generate all missing series thumbnails
    if config.schedule_generate_series_covers:
        tasks.append([lambda: TaskGenerateSeriesThumbnails(), 'generate book covers', False])

    if not config.config_use_google_drive and (
            config.schedule_generate_book_covers or config.config_content_thumbs_enabled):
        tasks.append([lambda: CacheMaintenance("inventory"), 'scan thumbnail cache', False])
    return tasks


def end_scheduled_tasks():
    worker = WorkerThread.get_instance()
    for __, __, __, task, __ in worker.tasks:
        if task.scheduled and task.is_cancellable:
            worker.end_task(task.id)


def register_scheduled_tasks(reconnect=True):
    scheduler = BackgroundScheduler()

    if scheduler:
        # Remove all existing jobs
        scheduler.remove_all_jobs()

        start = config.schedule_start_time
        duration = config.schedule_duration

        # Register scheduled tasks
        scheduler.schedule_tasks(tasks=get_scheduled_tasks(reconnect), trigger='cron', hour=start)
        end_time = calclulate_end_time(start, duration)
        scheduler.schedule(func=end_scheduled_tasks, trigger='cron', name="end scheduled task", hour=end_time.hour,
                           minute=end_time.minute)
        if (getattr(config, 'schedule_auto_maintenance', False) and not config.config_use_google_drive
                and not getattr(config, 'schedule_daily_paused', False)):
            from .tasks.gallery_discovery import resume_gallery
            scheduler.schedule(func=resume_gallery, trigger='interval', name='pending gallery discovery', minutes=5)

        # Kick-off tasks, if they should currently be running
        if should_task_be_running(start, duration):
            scheduler.schedule_tasks_immediately(tasks=get_scheduled_tasks(reconnect))


def register_startup_tasks():
    search_warmup.warm_async()
    scheduler = BackgroundScheduler()

    if scheduler:
        start = config.schedule_start_time
        duration = config.schedule_duration

        # Run scheduled tasks immediately for development and testing
        # Ignore tasks that should currently be running, as these will be added when registering scheduled tasks
        if constants.APP_MODE in ['development', 'test'] and not should_task_be_running(start, duration):
            scheduler.schedule_tasks_immediately(tasks=get_scheduled_tasks(False))


def should_task_be_running(start, duration):
    now = datetime.datetime.now()
    start_time = datetime.datetime.now().replace(hour=start, minute=0, second=0, microsecond=0)
    end_time = start_time + datetime.timedelta(hours=duration // 60, minutes=duration % 60)
    return start_time < now < end_time


def calclulate_end_time(start, duration):
    start_time = datetime.datetime.now().replace(hour=start, minute=0)
    return start_time + datetime.timedelta(hours=duration // 60, minutes=duration % 60)
