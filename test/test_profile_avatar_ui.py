"""Use the real profile form and navbar with synthetic images, no app.db."""
import unittest
from email.parser import BytesParser
from email.policy import default
from io import BytesIO
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader
from PIL import Image

if __package__:
    from .test_library_controls import ROOT, SITE, serve_library, sync_playwright
else:
    from test_library_controls import ROOT, SITE, serve_library, sync_playwright


def profile_html(url=None, public=True, profile=True, theme=1, household=False):
    def url_for(endpoint, **args):
        return "/static/" + args["filename"] if endpoint == "static" else "/" + endpoint

    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    env.filters.update(shortentitle=lambda value, length: value[:length], last_modified=str,
                       get_cover_srcset=str, get_series_srcset=str, cache_timestamp=str)
    env.globals.update(url_for=url_for, _=str, csrf_token=lambda: "csrf", get_flashed_messages=lambda **kw: [],
                       profile_avatar_url=lambda: url)
    user = dict(id=1, name="Demo", locale="zh_Hant_TW", is_authenticated=True, is_anonymous=False,
                role_admin=lambda: False, role_upload=lambda: False, role_edit_shelfs=lambda: True,
                role_anonymous=lambda: False, role_passwd=lambda: True, show_detail_random=lambda: False,
                view_settings={}, shelf=dict(all=lambda: []))
    return env.get_template("user_edit.html").render(
        g=dict(current_theme=theme, user=user), content=user, title="Profile", profile=profile,
        page="me" if profile else "admin", registered_oauth={}, profile_avatar_public=public,
        request=dict(args={}), pk_enabled=household, pk_base="/access")


def picture(fmt="PNG"):
    image = Image.new("RGB", (800, 400), "blue")
    image.paste("red", (0, 0, 400, 400))
    buf = BytesIO()
    image.save(buf, fmt)
    return dict(name="source." + fmt.lower(), mimeType="image/" + fmt.lower(), buffer=buf.getvalue())


class ProfileAvatarTemplate(unittest.TestCase):
    def test_profile_scope_and_disclosure(self):
        self.assertNotIn('id="avatar-file"', profile_html(profile=False))
        self.assertNotIn("登入前", profile_html(public=False))
        html = profile_html("/cover/1?v=1")
        self.assertIn("登入前", html)
        # Both navbar variants and the profile preview are present before JS loads.
        self.assertEqual(html.count('id="mobile-account-avatar"'), 1)
        self.assertEqual(html.count('id="account-avatar"'), 1)
        self.assertEqual(html.count('src="/cover/1?v=1"'), 3)
        self.assertLess(html.index('id="avatar-file"'), html.index('id="user_submit"'))


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class ProfileAvatarUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def render(self, touch=False, **kwargs):
        html = profile_html(**kwargs)
        page = self.browser.new_page(viewport=dict(width=820 if touch else 1440, height=900), has_touch=touch)
        self.addCleanup(page.close)
        page.set_default_timeout(3500)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        self.addCleanup(self.assertEqual, errors, [])
        self.posts = []
        self.reject = False

        def route(handler):
            request = handler.request
            if request.url.startswith("blob:"):
                return handler.continue_()
            if urlsplit(request.url).path == "/web.update_avatar":
                content_type = request.headers["content-type"]
                message = BytesParser(policy=default).parsebytes(
                    f"Content-Type: {content_type}\r\n\r\n".encode() + request.post_data_buffer)
                fields = {part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
                          for part in message.iter_parts()}
                self.posts.append(fields)
                if self.reject:
                    return handler.fulfill(status=422, json=dict(error="Try again"))
                return handler.fulfill(json=dict(url=None if "reset" in fields else "/cover/1?v=2"))
            return serve_library(handler, html)

        page.route("**/*", route)
        page.goto(SITE)
        # WebKit omits binary file contents from intercepted multipart requests.
        if self.browser.browser_type.name == "webkit":
            page.evaluate("""() => {
                const send = window.fetch;
                window.fetch = async (url, init) => {
                    const blob = init?.body instanceof FormData && init.body.get("avatar");
                    if (blob) window.uploadBytes = Array.from(new Uint8Array(await blob.arrayBuffer()));
                    return send(url, init);
                };
            }""")
        return page

    def uploaded(self, page):
        content = self.posts[-1]["avatar"]
        if self.browser.browser_type.name == "webkit":
            content = bytes(page.evaluate("window.uploadBytes"))
        return Image.open(BytesIO(content))

    def test_crop_upload_and_restore_preserve_form(self):
        page = self.render()
        page.fill("#email", "draft@example.test")
        self.assertEqual(page.locator("form #avatar-file").count(), 0)
        self.assertFalse(page.is_visible("#account-avatar"))
        with page.expect_file_chooser() as chooser:
            page.click("#avatar-choose")
        chooser.value.set_files(picture())
        canvas = page.locator("#avatar-crop canvas")
        canvas.wait_for()
        box = canvas.bounding_box()
        page.mouse.move(box["x"] + 80, box["y"] + 100)
        page.mouse.down()
        page.mouse.move(box["x"] + 240, box["y"] + 100, steps=4)
        page.mouse.up()
        page.press("#avatar-zoom", "ArrowRight")
        self.assertEqual(page.input_value("#avatar-zoom"), "105")
        canvas.press("ArrowLeft")
        page.click("#avatar-save")
        page.wait_for_selector(".profileDrop #account-avatar[src='/cover/1?v=2']")
        self.assertFalse(page.locator(".profileDrop svg").is_visible())
        fields, = self.posts
        self.assertEqual(set(fields), {"csrf_token", "avatar"})
        self.assertEqual(fields["csrf_token"], b"csrf")
        with self.uploaded(page) as result:
            self.assertEqual((result.format, result.size), ("JPEG", (384, 384)))
            self.assertGreater(result.getpixel((250, 190))[0], 240)
            self.assertLess(max(result.getpixel((5, 5))), 60)  # No source pixels outside the preview.
        page.click("#avatar-reset")
        page.click("#avatar-save")
        page.wait_for_selector(".profileDrop svg")
        self.assertFalse(page.is_visible("#account-avatar"))
        self.assertEqual(self.posts[1], dict(reset=b"1", csrf_token=b"csrf"))
        self.assertEqual(page.input_value("#email"), "draft@example.test")
        self.assertFalse(page.is_visible("#avatar-reset"))

    def test_touch_cancel_invalid_and_retry(self):
        page = self.render(touch=True, url="/cover/1?v=1")
        page.set_input_files("#avatar-file", dict(picture(), buffer=b"invalid"))
        page.wait_for_selector("#avatar-status:not(:empty)")
        page.set_input_files("#avatar-file", picture("JPEG"))
        page.tap("#avatar-cancel")
        page.set_input_files("#avatar-file", picture("WEBP"))
        canvas = page.locator("#avatar-crop canvas")
        canvas.wait_for()
        box = canvas.bounding_box()
        self.assertLessEqual(box["x"] + box["width"], 820)
        canvas.tap(position=dict(x=box["width"] * 0.75, y=box["height"] * 0.5))
        self.assertEqual(self.posts, [])
        self.reject = True
        page.tap("#avatar-save")
        page.wait_for_selector("#avatar-feedback:text('Try again')")
        self.assertEqual(page.get_attribute("#account-avatar", "src"), "/cover/1?v=1")
        self.reject = False
        page.tap("#avatar-save")
        page.wait_for_selector("#avatar-dialog", state="hidden")
        with self.uploaded(page) as result:
            self.assertGreater(result.getpixel((128, 190))[2], 240)

    def test_classic_theme_default_icon_and_cancel_reset(self):
        page = self.render(theme=0, url="/cover/1?v=1", public=False)
        self.assertTrue(page.is_visible("#top_user #account-avatar"))
        self.assertFalse(page.is_visible("#top_user .glyphicon-user"))
        page.click("#avatar-reset")
        page.keyboard.press("Escape")
        self.assertEqual(self.posts, [])
        page.click("#avatar-reset")
        page.click("#avatar-save")
        page.wait_for_selector("#top_user .glyphicon-user")
        self.assertFalse(page.is_visible("#account-avatar"))
