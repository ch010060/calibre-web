# -*- coding: utf-8 -*-

#   This file is part of the Calibre-Web (https://github.com/janeczku/calibre-web)
#     Copyright (C) 2020 monkey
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

import json
import os
import stat
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from lxml import etree

from cps import config, db, gdriveutils, logger
from cps.services.worker import CalibreTask, STAT_CANCELLED, STAT_ENDED
from cps.task_progress import partial, report, skipped
from flask_babel import lazy_gettext as N_

OPF_NAMESPACE = "http://www.idpf.org/2007/opf"
PURL_NAMESPACE = "http://purl.org/dc/elements/1.1/"

OPF = "{%s}" % OPF_NAMESPACE
PURL = "{%s}" % PURL_NAMESPACE

etree.register_namespace("opf", OPF_NAMESPACE)
etree.register_namespace("dc", PURL_NAMESPACE)

OPF_NS = {None: OPF_NAMESPACE}  # the default namespace (no prefix)
NSMAP = {'dc': PURL_NAMESPACE, 'opf': OPF_NAMESPACE}


class TaskBackupMetadata(CalibreTask):

    def __init__(self, export_language="en",
                 translated_title="Cover",
                 set_dirty=False,
                 task_message=N_('Backing up Metadata')):
        super(TaskBackupMetadata, self).__init__(task_message)
        self.log = logger.create()
        self.calibre_db = db.CalibreDB(expire_on_commit=False, init=True)
        self.export_language = export_language
        self.translated_title = translated_title
        self.set_dirty = set_dirty

    def run(self, worker_thread):
        if self.set_dirty:
            self.set_all_books_dirty()
        else:
            self.backup_metadata()

    def set_all_books_dirty(self):
        try:
            report("metadata_mark")
            books = self.calibre_db.session.query(db.Books).all()
            for index, book in enumerate(books, 1):
                if self.stat in (STAT_CANCELLED, STAT_ENDED):
                    break
                self.calibre_db.set_metadata_dirty(book.id)
                self.progress = index / len(books)
                report("metadata_mark", index, len(books), "books")
            self.calibre_db.session.commit()
            if self.stat not in (STAT_CANCELLED, STAT_ENDED):
                if not books:
                    skipped()
                self._handleSuccess()
        except Exception as ex:
            self.log.debug('Error adding book for backup: ' + str(ex))
            self._handleError('Error adding book for backup: ' + str(ex))
            self.calibre_db.session.rollback()
        self.calibre_db.session.close()

    def backup_metadata(self):
        session = self.calibre_db.session
        book_id = None
        failures = []
        try:
            report("metadata")
            dirty = db.Metadata_Dirtied
            metadata_backup = session.query(dirty.id, dirty.book).order_by(dirty.id).all()
            custom_columns = session.query(db.CustomColumns).order_by(db.CustomColumns.label).all()
            for index, (marker, book_id) in enumerate(metadata_backup, 1):
                if self.stat in (STAT_CANCELLED, STAT_ENDED):
                    return
                book = session.query(db.Books).filter_by(id=book_id).one_or_none()
                try:
                    if book:
                        self.open_metadata(book, custom_columns)
                    else:
                        self.log.debug("Discarding metadata backup for deleted book %s", book_id)
                except OSError as ex:
                    # Keep the marker for retry without blocking the rest of the queue.
                    failures.append(book_id)
                    self.log.debug("Cannot back up metadata for book %s: %s", book_id, ex)
                else:
                    session.query(dirty).filter_by(id=marker, book=book_id).delete()
                    session.commit()
                self.progress = index / len(metadata_backup)
                report("metadata", index, len(metadata_backup), "books", failed=len(failures))
            if self.stat in (STAT_CANCELLED, STAT_ENDED):
                return
            if failures:
                if len(failures) < len(metadata_backup):
                    partial()
                self._handleError("Metadata backup failed for {} book(s), first ID: {}".format(
                    len(failures), failures[0]))
            else:
                if not metadata_backup:
                    skipped()
                self._handleSuccess()
        except Exception as ex:
            self.log.debug("Error creating metadata backup for book %s: %s", book_id, ex)
            self._handleError('Error creating metadata backup: ' + str(ex))
            session.rollback()
        finally:
            session.close()

    def open_metadata(self, book, custom_columns):
        if config.config_use_google_drive:
            if not gdriveutils.is_gdrive_ready():
                raise Exception('Google Drive is configured but not ready')

            web_content_link = gdriveutils.get_metadata_backup_via_gdrive(book.path)
            if not web_content_link:
                raise Exception('Google Drive cover url not found')

            stream = None
            try:
                stream = urlopen(web_content_link)
            except Exception as ex:
                # Bubble exception to calling function
                self.log.debug('Error reading metadata.opf: ' + str(ex))       # ToDo Check whats going on
                raise ex
            finally:
                if stream is not None:
                    stream.close()
        else:
            book_metadata_filepath = os.path.join(config.config_calibre_dir, book.path, 'metadata.opf')
            self.create_new_metadata_backup(book, custom_columns, book_metadata_filepath)

    def create_new_metadata_backup(self, book, custom_columns, book_metadata_filepath):
        # generate root package element
        package = etree.Element(OPF + "package", nsmap=OPF_NS)
        package.set("unique-identifier", "uuid_id")
        package.set("version", "2.0")

        # generate metadata element and all subelements of it
        metadata = etree.SubElement(package, "metadata", nsmap=NSMAP)
        identifier = etree.SubElement(metadata, PURL + "identifier", id="calibre_id", nsmap=NSMAP)
        identifier.set(OPF + "scheme", "calibre")
        identifier.text = str(book.id)
        identifier2 = etree.SubElement(metadata, PURL + "identifier", id="uuid_id", nsmap=NSMAP)
        identifier2.set(OPF + "scheme", "uuid")
        identifier2.text = book.uuid
        title = etree.SubElement(metadata, PURL + "title", nsmap=NSMAP)
        title.text = book.title
        for author in book.authors:
            creator = etree.SubElement(metadata, PURL + "creator", nsmap=NSMAP)
            creator.text = str(author.name)
            creator.set(OPF + "file-as", book.author_sort)     # ToDo Check
            creator.set(OPF + "role", "aut")
        contributor = etree.SubElement(metadata, PURL + "contributor", nsmap=NSMAP)
        contributor.text = "calibre (5.7.2) [https://calibre-ebook.com]"
        contributor.set(OPF + "file-as", "calibre")     # ToDo Check
        contributor.set(OPF + "role", "bkp")

        date = etree.SubElement(metadata, PURL + "date", nsmap=NSMAP)
        date.text = '{d.year:04}-{d.month:02}-{d.day:02}T{d.hour:02}:{d.minute:02}:{d.second:02}'.format(d=book.pubdate)
        if book.comments:
            for b in book.comments:
                description = etree.SubElement(metadata, PURL + "description", nsmap=NSMAP)
                description.text = b.text
        if not book.languages:
            language = etree.SubElement(metadata, PURL + "language", nsmap=NSMAP)
            language.text = self.export_language
        else:
            for b in book.languages:
                language = etree.SubElement(metadata, PURL + "language", nsmap=NSMAP)
                language.text = str(b.lang_code)
        for b in book.tags:
            subject = etree.SubElement(metadata, PURL + "subject", nsmap=NSMAP)
            subject.text = str(b.name)
        etree.SubElement(metadata, "meta", name="calibre:author_link_map",
                         content=json.dumps({a.name: "" for a in book.authors}, ensure_ascii=False),
                         nsmap=NSMAP)
        for b in book.series:
            etree.SubElement(metadata, "meta", name="calibre:series",
                             content=str(str(b.name)),
                             nsmap=NSMAP)
        if book.series:
            etree.SubElement(metadata, "meta", name="calibre:series_index",
                             content=str(book.series_index),
                             nsmap=NSMAP)
        etree.SubElement(metadata, "meta", name="calibre:timestamp",
                         content='{d.year:04}-{d.month:02}-{d.day:02}T{d.hour:02}:{d.minute:02}:{d.second:02}'.format(
                             d=book.timestamp),
                         nsmap=NSMAP)
        etree.SubElement(metadata, "meta", name="calibre:title_sort",
                         content=book.sort,
                         nsmap=NSMAP)
        sequence = 0
        for cc in custom_columns:
            value = None
            extra = None
            cc_entry = getattr(book, "custom_column_" + str(cc.id))
            if cc_entry:
                value = [entry.value for entry in cc_entry] if cc.is_multiple else cc_entry[0].value
                if cc.datatype == "datetime" and value is not None:
                    value = value.isoformat()
                extra = getattr(cc_entry[0], "extra", None)
            etree.SubElement(metadata, "meta", name="calibre:user_metadata:#{}".format(cc.label),
                             content=cc.to_json(value, extra, sequence),
                             nsmap=NSMAP)
            sequence += 1

        # generate guide element and all sub elements of it
        # Title is translated from default export language
        guide = etree.SubElement(package, "guide")
        etree.SubElement(guide, "reference", type="cover", title=self.translated_title, href="cover.jpg")

        # Keep a previous OPF intact if serialization or the filesystem fails.
        doc = etree.ElementTree(package)
        with TemporaryDirectory(dir=os.path.dirname(book_metadata_filepath)) as folder:
            temporary = os.path.join(folder, "metadata.opf")
            with open(temporary, "wb") as f:
                doc.write(f, xml_declaration=True, encoding='utf-8', pretty_print=True)
                f.flush()
                os.fsync(f.fileno())
            if os.path.exists(book_metadata_filepath):
                if not os.access(book_metadata_filepath, os.W_OK):
                    raise PermissionError(book_metadata_filepath)
                os.chmod(temporary, stat.S_IMODE(os.stat(book_metadata_filepath).st_mode))
            os.replace(temporary, book_metadata_filepath)

    @property
    def name(self):
        return "Metadata backup"

    # needed for logging
    def __str__(self):
        if self.set_dirty:
            return "Queue all books for metadata backup"
        else:
            return "Perform metadata backup"

    @property
    def is_cancellable(self):
        return True
