"""Read-only dashboard aggregates scoped to the administrator's accessible books."""

from flask_babel import gettext as _
from flask_login import current_user
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError

from . import calibre_db, db, logger


def _distribution(session, visible, tags):
    # Every book contributes to one slice, even with multiple classification tags.
    # Select the first name deterministically rather than depending on link order.
    name = func.trim(func.substr(db.Tags.name, 4))
    classified = (tags.with_entities(visible.c.id, func.min(name).label("name"))
                  .filter(func.substr(db.Tags.name, 1, 3).in_(("分類:", "分類：")), name != "")
                  .group_by(visible.c.id).subquery())
    group_by = "category"
    if not session.query(classified).first():
        group_by = "series"
        link = db.books_series_link.c
        classified = (session.query(visible.c.id, func.min(db.Series.name).label("name"))
                      .join(db.books_series_link, link.book == visible.c.id)
                      .join(db.Series, db.Series.id == link.series)
                      .group_by(visible.c.id).subquery())

    tw = getattr(current_user, "locale", "") in ("zh_Hant_TW", "zh_TW", "zh-Hant-TW")
    missing = "未分類" if tw else _("Uncategorized")
    other = "其他" if tw else _("Other")
    label = func.coalesce(func.nullif(classified.c.name, ""), missing)
    counts = (session.query(label, func.count()).select_from(visible)
              .outerjoin(classified, classified.c.id == visible.c.id)
              .group_by(label).order_by(func.count().desc(), label))
    slices = [(title, count) for title, count in counts]
    if len(slices) > 5:
        # A library may already contain an explicit "Other" category.
        kept = [(title, count) for title, count in slices if title != other][:4]
        remainder = sum(n for _, n in slices) - sum(n for _, n in kept)
        slices = kept + [(other, remainder)]
    return group_by, slices


def library_metrics():
    """Include archived and foreign-language books, retaining all access restrictions."""
    session = calibre_db.session
    if session is None:
        return None
    try:
        with session.no_autoflush:
            visible = (session.query(db.Books.id)
                       .filter(calibre_db.common_filters(allow_show_archived=True, return_all_languages=True))
                       .cte("visible_books"))

            def related_count(model, link, key):
                return (session.query(func.count(model.id.distinct())).select_from(visible)
                        .join(link, link.c.book == visible.c.id).join(model, model.id == key).scalar())

            link = db.books_tags_link.c
            tagged = (session.query(visible.c.id).select_from(visible)
                      .join(db.books_tags_link, link.book == visible.c.id)
                      .join(db.Tags, db.Tags.id == link.tag))
            number = func.count(visible.c.id.distinct())
            top = (tagged.with_entities(db.Tags.name, number).group_by(db.Tags.name)
                   .order_by(number.desc(), db.Tags.name).limit(10))
            group_by, categories = _distribution(session, visible, tagged)
            return dict(
                books=sum(total for _, total in categories),
                authors=related_count(db.Authors, db.books_authors_link, db.books_authors_link.c.author),
                publishers=related_count(db.Publishers, db.books_publishers_link, db.books_publishers_link.c.publisher),
                tags=tagged.with_entities(func.count(db.Tags.id.distinct())).scalar(),
                top_tags=[(name, count) for name, count in top],
                group_by=group_by,
                categories=categories,
            )
    except (SQLAlchemyError, OSError) as error:
        logger.create().warning("Library dashboard unavailable (%s)", type(error).__name__)
        return None
