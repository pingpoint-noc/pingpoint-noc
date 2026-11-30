"""Draws the PingPoint icon: web/static/favicon.svg and the PNG icons of the installable app (web/static/pwa/).

One drawing, three framings: the favicon and the 192/512 icons are a rounded square, the Apple touch icon a full square (iOS rounds
it itself) and the maskable icon a full square with the logo inside the central 70 % (Android crops it to a circle or a squircle).
The PNGs are rendered with Chromium through Playwright (the optional `browser` extra): python tools/make_icons.py
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "web" / "static"

GRADIENT = (
    '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0" stop-color="#0067d1"/><stop offset="1" stop-color="#542ca4"/></linearGradient></defs>'
)
# PingPoint: the point that answers and two rings of the ping around it. The rings fill the square and the strokes are thick so the
# mark reads at 16 px in a browser tab.
LOGO = (
    '<circle cx="32" cy="32" r="26" fill="none" stroke="#fff" stroke-opacity=".6" stroke-width="6"/>'
    '<circle cx="32" cy="32" r="15" fill="none" stroke="#fff" stroke-width="6"/>'
    '<circle cx="32" cy="32" r="7.5" fill="#37d492"/>'
)


def svg(rounded=True, logo_scale=1.0, size=None):
    corner = ' rx="14"' if rounded else ""
    mark = LOGO if logo_scale == 1.0 else '<g transform="translate(32 32) scale(%s) translate(-32 -32)">%s</g>' % (logo_scale, LOGO)
    box = ' width="%d" height="%d"' % (size, size) if size else ""
    return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"%s>%s<rect width="64" height="64"%s fill="url(#g)"/>%s</svg>' % (
        box, GRADIENT, corner, mark)


ICONS = (
    ("pwa/icon-192.png", 192, dict(rounded=True)),
    ("pwa/icon-512.png", 512, dict(rounded=True)),
    ("pwa/apple-touch-icon.png", 180, dict(rounded=False)),
    ("pwa/icon-maskable-512.png", 512, dict(rounded=False, logo_scale=0.7)),
)


def main():
    (STATIC / "favicon.svg").write_text(
        svg().replace("<defs>", "\n  <defs>").replace("</defs>", "</defs>\n  ").replace("<circle", "\n  <circle", 1) + "\n", encoding="utf-8"
    )
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for name, size, options in ICONS:
            page = browser.new_page(viewport={"width": size, "height": size}, device_scale_factor=1)
            page.set_content('<body style="margin:0;background:transparent">%s</body>' % svg(size=size, **options))
            page.screenshot(path=str(STATIC / name), omit_background=True)
            page.close()
            print("wrote", name, size)
        browser.close()


if __name__ == "__main__":
    main()
