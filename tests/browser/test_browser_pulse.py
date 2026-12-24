"""Browser test: the Machine Pulse panel on the Overview (rows, one tab stop, keyboard, jump to the timeline). Optional (Playwright)."""

import unittest

from .support import BrowserTestCase


class PulseBoardTest(BrowserTestCase):
    WITH_USER = False

    def open_pulse(self):
        page = self.open_page()
        page.wait_for_selector("#pulse-board .pulse-row")
        return page

    def test_one_row_per_machine_and_a_cell_per_slice(self):
        page = self.open_pulse()
        devices = page.evaluate("[...document.querySelectorAll('#device-select option')].filter(o => o.value !== '*' && o.value !== 'all').length")
        rows = page.locator("#pulse-board .pulse-row").count()
        self.assertEqual(rows, devices)
        cells_per_row = page.evaluate("document.querySelector('#pulse-board .pulse-row').querySelectorAll('.pulse-cell').length")
        self.assertEqual(cells_per_row, 30, "the default 15 minute window has 30 slices")
        page.click(".range-pill-btn[data-range='1h']")
        page.wait_for_function("document.querySelector('#pulse-board .pulse-row').querySelectorAll('.pulse-cell').length === 60")

    def test_the_grid_is_one_tab_stop_with_arrow_keys_and_a_text_label_per_cell(self):
        page = self.open_pulse()
        self.assertEqual(page.get_attribute("#pulse-board", "role"), "grid")
        self.assertEqual(page.locator("#pulse-board .pulse-cell[tabindex='0']").count(), 1)
        labels = page.eval_on_selector_all("#pulse-board .pulse-cell", "els => els.map(e => e.getAttribute('aria-label'))")
        self.assertTrue(all(any(w in label for w in ("ok", "down", "alert", "no data")) for label in labels))
        page.locator("#pulse-board .pulse-cell[tabindex='0']").focus()
        before = page.evaluate("Number(document.activeElement.getAttribute('data-c'))")
        page.keyboard.press("ArrowLeft")
        self.assertEqual(page.evaluate("Number(document.activeElement.getAttribute('data-c'))"), before - 1)
        page.keyboard.press("Home")
        self.assertEqual(page.evaluate("Number(document.activeElement.getAttribute('data-c'))"), 0)
        page.keyboard.press("ArrowDown")
        self.assertEqual(page.evaluate("Number(document.activeElement.getAttribute('data-r'))"), 1)
        self.assertEqual(page.locator("#pulse-board .pulse-cell[tabindex='0']").count(), 1)

    def test_enter_on_a_cell_opens_the_timeline_at_that_moment(self):
        page = self.open_pulse()
        cell = page.locator("#pulse-board .pulse-cell[tabindex='0']")
        cell.focus()
        ts = int(cell.get_attribute("data-ts"))
        page.keyboard.press("Enter")
        page.wait_for_function("document.getElementById('tab-timeline').classList.contains('active')")
        self.assertEqual(page.evaluate("STATE.timelineAtUtc"), ts)

    def page_at(self, width, path="/"):
        context = self.browser.new_context(color_scheme="dark", viewport={"width": width, "height": 900})
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(10000)
        page.goto(self.server.base_url + path)
        page.wait_for_selector("#pulse-board .pulse-row")
        if "board=1" in path:
            page.wait_for_function("document.body.classList.contains('board-mode')")  # the link is applied after the first load
        return page

    def test_no_sideways_page_scroll_at_any_width_and_phone_cells_stay_finger_sized(self):
        for width in (390, 600, 768, 1000, 1280, 1519, 1520, 1920, 2560):
            page = self.page_at(width)
            page.wait_for_timeout(300)
            metrics = page.evaluate(
                """() => ({ overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                            cell: document.querySelector('.pulse-cell').getBoundingClientRect().width })"""
            )
            self.assertLessEqual(metrics["overflow"], 0, "page scrolls sideways at %d px" % width)
            if width <= 700:
                self.assertGreaterEqual(metrics["cell"], 9.5, "cells too narrow to tap at %d px" % width)
            else:
                self.assertGreaterEqual(metrics["cell"], 12, "cells too narrow at %d px" % width)

    def test_the_phone_header_is_three_tidy_rows_and_its_menu_stays_on_screen(self):
        for width in (320, 356, 386, 390, 412, 600, 700):
            page = self.page_at(width)
            edge = page.evaluate("(h => h.getBoundingClientRect().right - parseFloat(getComputedStyle(h).paddingRight))(document.querySelector('header.noc-navbar'))")  # a scrollbar gutter may be reserved
            page.evaluate("document.querySelector('.alert-strip').classList.add('hidden');"
                          " document.getElementById('global-status-text').textContent = 'All Systems Operational'")  # the widest usual badge
            box = lambda selector: page.locator(selector).first.bounding_box()
            middle = lambda b: b["y"] + b["height"] / 2
            right = lambda b: b["x"] + b["width"]
            rows = (("#brand-home", "#theme-toggle", "#tools-menu"),
                    ("#global-status-badge", "#refresh-btn", ".clock-display" if width > 385 else "#pause-btn"),  # a narrow phone hides the clock
                    (".time-range-toggle", "#nav-menu-btn"))
            for row in rows:
                middles = [middle(box(s)) for s in row]
                self.assertLess(max(middles) - min(middles), 6, "%s not on one row at %d px: %s" % (row, width, middles))
                self.assertAlmostEqual(right(box(row[-1])), edge, delta=2, msg="%s not at the edge at %d px" % (row[-1], width))
            page.click("#tools-menu summary")
            menu = box("#tools-menu .tools-list")
            self.assertGreaterEqual(menu["x"], 0, "menu leaves the screen at %d px" % width)
            self.assertLessEqual(right(menu), width, "menu leaves the screen at %d px" % width)

    def test_the_status_badge_lines_up_with_what_is_under_it(self):
        left = "s => document.querySelector(s).getBoundingClientRect().left"
        for width in (390, 932, 1920):
            page = self.page_at(width, "/#/overview?board=1")
            self.assertAlmostEqual(page.evaluate(left, "#global-status-badge"), page.evaluate(left, "#pulse-panel"), delta=1,
                                   msg="badge and panel edges differ on the board at %d px" % width)
        page = self.page_at(390)
        page.evaluate("document.querySelector('.alert-strip').classList.add('hidden')")
        self.assertAlmostEqual(page.evaluate(left, "#global-status-badge"), page.evaluate(left, "#brand-home"), delta=1)

    def test_each_machine_shows_its_figures_beside_its_history(self):
        page = self.page_at(1400)
        figures = page.eval_on_selector_all(
            "#pulse-board .pulse-row", "els => els.map(e => [...e.querySelectorAll('.pulse-figure')].map(f => f.textContent))")
        self.assertTrue(all(len(f) == 4 for f in figures))
        self.assertTrue(any(value.endswith("%") for row in figures for value in row))
        self.assertIn(" up", page.inner_text("#pulse-subtitle"))

    def test_the_legend_swatches_sit_on_the_centre_line_of_their_text(self):
        page = self.open_pulse()
        offsets = page.evaluate(
            """() => [...document.querySelectorAll('.pulse-legend li')].map(li => {
                const k = li.querySelector('.pulse-key span').getBoundingClientRect();
                const t = li.getBoundingClientRect();
                return Math.abs((k.top + k.bottom) / 2 - (t.top + t.bottom) / 2);
            })"""
        )
        self.assertEqual(len(offsets), 6)
        self.assertLess(max(offsets), 1.5)

    def test_medium_windows_keep_the_figures_and_the_cells_their_room(self):
        for width, shown in ((768, 2), (932, 4), (1000, 4)):
            page = self.page_at(width)
            page.wait_for_timeout(300)
            metrics = page.evaluate(
                """() => {
                    const row = document.querySelector('.pulse-row');
                    const figures = [...row.querySelectorAll('.pulse-figure')].filter(f => f.offsetWidth > 0);
                    const heads = [...document.querySelectorAll('.pulse-cols span')].filter(f => f.offsetWidth > 0);
                    return { figures: figures.length, heads: heads.length,
                             drift: Math.max(...figures.map((f, i) => Math.abs(f.getBoundingClientRect().right - heads[i].getBoundingClientRect().right))),
                             cell: row.querySelector('.pulse-cell').getBoundingClientRect().width };
                }"""
            )
            self.assertEqual((metrics["figures"], metrics["heads"]), (shown, shown), "at %d px" % width)
            self.assertLess(metrics["drift"], 1.5, "figures out of line with their headings at %d px" % width)
            self.assertGreaterEqual(metrics["cell"], 12, "cells too narrow at %d px" % width)

    def test_board_only_fits_the_window_at_any_size(self):
        for width, height in ((360, 480), (500, 400), (932, 1233), (1280, 720), (1920, 1080)):
            page = self.page_at(width, "/#/overview?board=1")
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(300)
            m = page.evaluate(
                """() => {
                    const board = document.getElementById('pulse-board');
                    const rows = [...board.querySelectorAll('.pulse-row')].map(r => r.getBoundingClientRect().height);
                    const hidden = s => document.querySelector(s).offsetWidth === 0;
                    const mid = e => { const r = e.getBoundingClientRect(); return (r.top + r.bottom) / 2; };
                    const row = board.querySelectorAll('.pulse-row')[1];
                    const bar = row.querySelector('.pulse-c-o > span');
                    return { drift: bar && bar.offsetHeight ? Math.abs(mid(bar) - mid(row.querySelector('.pulse-name'))) : 0,
                             x: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                             y: document.documentElement.scrollHeight - document.documentElement.clientHeight,
                             inner: board.scrollWidth - board.clientWidth, bottom: board.getBoundingClientRect().bottom,
                             min: Math.min(...rows), max: Math.max(...rows), cells: !hidden('.pulse-cell'),
                             exit: !hidden('#board-exit-btn'), badge: !hidden('#global-status-badge'),
                             chrome: ['.noc-nav-tabs', '.noc-navbar-controls', '#alerts-section', '.pulse-legend'].every(hidden) };
                }"""
            )
            size = "at %dx%d" % (width, height)
            self.assertLessEqual(m["x"], 0, "page scrolls sideways " + size)
            self.assertLessEqual(m["y"], 0, "page scrolls down " + size)
            self.assertLessEqual(m["inner"], 0, "board scrolls sideways " + size)
            self.assertLessEqual(m["bottom"], height, "board runs off the window " + size)
            self.assertGreaterEqual(m["min"], 19.5, size)
            self.assertLessEqual(m["max"], 36.5, size)
            self.assertLess(m["drift"], 2, "bars out of line with the name " + size)
            self.assertEqual(m["cells"], width > 700, "history " + size)
            self.assertTrue(m["exit"] and m["badge"] and m["chrome"], size)

    def test_board_only_is_entered_and_left_by_key_button_link_and_history(self):
        page = self.open_pulse()
        page.wait_for_function("ROUTE.ready")
        on = "document.body.classList.contains('board-mode') && STATE.boardMode"
        off = "!document.body.classList.contains('board-mode') && !STATE.boardMode"
        page.keyboard.press("b")
        self.assertTrue(page.evaluate(on))
        self.assertEqual(page.evaluate("location.hash"), "#/overview?board=1")
        page.keyboard.press("Escape")
        self.assertTrue(page.evaluate(off))
        self.assertEqual(page.evaluate("location.hash"), "")
        page.go_back()
        page.wait_for_function(on)
        page.click("#board-exit-btn")
        self.assertTrue(page.evaluate(off))
        page.keyboard.press("b")
        page.keyboard.press("v")
        self.assertTrue(page.evaluate("STATE.tvMode && !STATE.boardMode"))
        page.keyboard.press("b")
        self.assertTrue(page.evaluate("STATE.boardMode && !STATE.tvMode"))
        page.click("#global-status-badge")
        self.assertTrue(page.evaluate(off))
        page.keyboard.press("b")
        page.locator("#pulse-board .pulse-name").first.click()
        self.assertTrue(page.evaluate(off))
        self.assertNotIn("board", page.evaluate("location.hash"))

    def test_board_only_leaves_no_empty_room_and_cuts_nothing(self):
        measure = """() => {
            const visible = [...document.querySelectorAll('#pulse-panel, .board-card, .board-links .btn')].filter(e => e.offsetHeight > 0);
            const cut = [...document.querySelectorAll('.board-list')].filter(l => l.offsetHeight > 0).some(l => {
                const box = l.getBoundingClientRect();
                return [...l.children].some(li => { const r = li.getBoundingClientRect(); return !li.inert && (r.bottom > box.bottom + 1 || r.right > box.right + 1); });
            });
            return { gap: innerHeight - Math.max(...visible.map(e => e.getBoundingClientRect().bottom)), cut: cut,
                     x: document.documentElement.scrollWidth - innerWidth,
                     previews: [...document.querySelectorAll('.board-card')].filter(e => e.offsetHeight > 0).length };
        }"""
        for width, height in ((360, 480), (360, 844), (500, 400), (932, 1233), (1280, 720), (1920, 1080), (2560, 1440)):
            page = self.page_at(width, "/#/overview?board=1")
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(500)
            m = page.evaluate(measure)
            size = "at %dx%d" % (width, height)
            self.assertLessEqual(m["gap"], 60, "empty room under the board " + size)
            self.assertLessEqual(m["x"], 0, size)
            self.assertFalse(m["cut"], "an entry is cut " + size)
            if height >= 1000:
                self.assertEqual(m["previews"], 3, size)
        # Many machines: the table takes the window and the rest stands aside
        page.set_viewport_size({"width": 932, "height": 700})
        page.evaluate("""() => { setPaused(true); const row = PULSE.rows[0];
            renderPulse({ range: '15m', start_utc: 0, bucket_seconds: 30, cells: row.cells.length,
                          rows: Array.from({ length: 40 }, (_, i) => ({ ...row, id: 'm' + i, name: 'machine ' + i })) }); }""")
        page.wait_for_timeout(300)
        m = page.evaluate(measure)
        self.assertEqual(m["previews"], 0)
        self.assertEqual(page.evaluate("document.documentElement.scrollHeight - innerHeight"), 0)

    def test_board_previews_and_shortcuts_open_their_views(self):
        page = self.page_at(1400, "/#/overview?board=1")
        page.set_viewport_size({"width": 1400, "height": 1200})
        page.wait_for_selector("#board-logs .board-item")
        page.wait_for_selector("#board-usage .board-item")
        page.wait_for_selector("#board-alerts .board-item")
        page.wait_for_function("ROUTE.ready")
        for target, tab in ((".board-links [data-view='tab-topology']", "tab-topology"),
                            (".board-links [data-view='tab-settings']", "tab-settings"),
                            (".board-links [data-view='tab-syslog']", "tab-syslog"),
                            (".board-title[data-view='tab-health']", "tab-health"),
                            ("#board-usage .board-item", "tab-machine"),
                            ("#board-logs .board-item", "tab-syslog"),
                            ("#board-alerts .board-item", "tab-timeline"),
                            (".board-links [data-view='alerts']", "tab-overview")):
            page.evaluate("goHome(); toggleBoardMode(true)")
            page.locator(target).first.click()
            page.wait_for_function("STATE.activeTab === %r && !STATE.boardMode" % tab)

    def test_board_logs_are_shown_as_text_and_only_asked_for_on_the_board(self):
        context = self.browser.new_context(viewport={"width": 1400, "height": 1200})
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(10000)
        asked = []
        markup = "<img src=x onerror=window.pwned=1>"

        def answer(route):
            asked.append(route.request.url)
            route.fulfill(json={"events": [{"ts_utc": 0, "device_id": "a", "device_name": markup, "severity": "err", "message": markup}]})

        page.route("**/api/logs?limit=20", answer)
        page.goto(self.server.base_url)
        page.wait_for_selector("#pulse-board .pulse-row")
        page.wait_for_function("ROUTE.ready")
        self.assertEqual(asked, [])
        page.keyboard.press("b")
        page.wait_for_selector("#board-logs .board-item")
        self.assertEqual(page.text_content("#board-logs .board-text"), markup)
        self.assertEqual(page.locator("#board-logs img").count(), 0)

    def test_the_machine_name_selects_that_machine(self):
        page = self.open_pulse()
        name = page.locator("#pulse-board .pulse-name").nth(1)
        device = name.get_attribute("data-device")
        name.click()
        page.wait_for_function("document.getElementById('device-select').value === %r" % device)


if __name__ == "__main__":
    unittest.main()
