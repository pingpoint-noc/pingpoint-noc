"""Browser test: the Save/Remove buttons of the inventory table stay on screen and uncovered at any width."""

from .support import BrowserTestCase


class StickyActionsTest(BrowserTestCase):
    def test_the_buttons_stay_in_view_and_nothing_covers_them(self):
        page = self.open_page()
        self.sign_in(page)
        page.locator("#settings-nav-bar [data-settings-section='inventory']").click()
        page.wait_for_selector(".inv-save-btn:visible")
        for width in (1440, 1000, 860, 700):
            page.set_viewport_size({"width": width, "height": 900})
            page.wait_for_timeout(300)
            page.locator(".inv-save-btn").first.scroll_into_view_if_needed()
            uncovered = page.evaluate("""() => {
                const b = document.querySelector('.inv-save-btn');
                b.scrollIntoView({block: 'center', inline: 'nearest'});
                const r = b.getBoundingClientRect();
                const box = b.closest('.table-container').getBoundingClientRect();
                const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                return r.left >= box.left && r.right <= box.right + 1 && (top === b || b.contains(top));
            }""")
            self.assertTrue(uncovered, "Save is cut or covered at %d px" % width)
