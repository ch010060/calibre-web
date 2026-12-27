"""Render bylines without starting a server or opening a library."""
import unittest

from jinja2 import Environment, FileSystemLoader

if __package__:
    from .test_library_controls import ROOT, library_page
else:
    from test_library_controls import ROOT, library_page


class UnsignedTemplatesTest(unittest.TestCase):
    def test_lists_use_publisher_when_unsigned(self):
        for section in ("newest", "author", "search", "shelf", "discover"):
            for theme in (0, 1):
                with self.subTest(section=section, theme=theme):
                    html = library_page(section=section, theme=theme, books=[("Sample", "Unknown")], metadata=True)
                    self.assertNotIn("Unknown", html)
                    self.assertIn('/publisher/stored/32', html)

    def test_gallery_and_detail_credits(self):
        env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
        env.filters.update(yesno=lambda *args: "fragment.html", cache_timestamp=str, get_cover_srcset=str,
                           get_series_srcset=str, last_modified=lambda book: 1, content_page_count=lambda book: 2,
                           formatfloat=lambda value, digits: value, escapedlink=lambda url, name: name)
        user = dict(locale="en", role_viewer=lambda: True, role_download=lambda: False,
                    role_edit=lambda: False, check_visibility=lambda mask: False)
        book = dict(id=1, reader_list=["cbz"], data=[dict(format="CBZ")], ratings=[], languages=[],
                    pubdate="0101-01-01", publishers=[dict(id=2, name="Press")],
                    series=[dict(id=4, name="Series")], series_index=1)
        template = env.get_template("detail.html")
        for mode, names, publisher in (("", ["Unknown"], True), ("blank", ["Unknown"], False),
                                       ("publisher", ["Unknown"], True), ("author", ["Writer"], False),
                                       ("", ["Unknown", "Writer", "Other"], True)):
            book["ordered_authors"] = [dict(id=i, name=name) for i, name in enumerate(names)]
            for xhr in (True, False):
                with self.subTest(mode=mode, names=names, xhr=xhr):
                    html = template.render(
                        entry=book, is_xhr=xhr, g=dict(current_theme=1, user=user),
                        config=dict(config_content_thumbs_enabled=True), gallery_summary=dict(status="new", total=2),
                        page_favorites_url="/stars", url_for=lambda endpoint, **params: "/" + params.get("data", endpoint),
                        _=lambda text, **kw: text, csrf_token=str, book_credit_mode=lambda entry: mode)
                    self.assertNotIn("Unknown", html)
                    self.assertEqual(html.count('href="/publisher"'), int(publisher))
                    self.assertEqual(html.count('href="/author"'), len(names) - names.count("Unknown"))
                    if not xhr:
                        self.assertIn('class="gh-series"', html)
                        self.assertEqual('class="gh-author"' in html, "Writer" in names)
