"""The demonstration page (demo/ui/index.html): self-contained, navigable, named controls.

Reads the file the page server serves at /. Standard library only.
"""

import re
from html.parser import HTMLParser
from pathlib import Path

PAGE = Path(__file__).resolve().parents[2] / "demo" / "ui" / "index.html"
EXTERNAL = re.compile(r"""(?:https?:)?//[A-Za-z0-9.-]+\.[A-Za-z]{2,}""")


class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ids, self.hrefs, self.labels_for = set(), [], set()
        self.controls = []  # (tag, attrs, text)
        self._open = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "id" in a:
            self.ids.add(a["id"])
        if tag == "a" and "href" in a:
            self.hrefs.append(a["href"])
        if tag == "label" and "for" in a:
            self.labels_for.add(a["for"])
        if tag in ("button", "select", "input", "textarea"):
            self.controls.append([tag, a, ""])
            self._open = self.controls[-1] if tag == "button" else None

    def handle_endtag(self, tag):
        if tag == "button":
            self._open = None

    def handle_data(self, data):
        if self._open is not None:
            self._open[2] += data


def parse():
    page = Page()
    page.feed(PAGE.read_text(encoding="utf-8"))
    return page


def test_no_external_urls_in_the_served_page():
    text = PAGE.read_text(encoding="utf-8")
    found = EXTERNAL.findall(text)
    assert found == [], found
    # Nothing is loaded from elsewhere: no src, no stylesheet link, no @import, no url() to another host.
    assert not re.search(r"""<(script|img|iframe|link)[^>]+(src|href)=["'](?!/|#)""", text)
    assert "@import" not in text


def test_every_in_page_link_resolves_to_an_element():
    page = parse()
    targets = [h[1:] for h in page.hrefs if h.startswith("#")]
    assert targets, "the page has in-page links"
    missing = [t for t in targets if t not in page.ids]
    assert missing == [], missing


def test_every_nav_group_link_points_at_a_section():
    page = parse()
    for required in ("overview", "apps", "withdraw", "stale", "shred", "asof", "seal", "ingest", "verifier", "ask", "attacks", "scale",
                     "audit", "results", "e1", "scripts", "status", "browse"):
        assert f"#{required}" in page.hrefs and required in page.ids, required


def test_every_button_and_form_control_has_an_accessible_name():
    page = parse()
    unnamed = []
    for tag, attrs, text in page.controls:
        name = attrs.get("aria-label") or attrs.get("aria-labelledby") or (text.strip() if tag == "button" else "")
        if tag != "button" and not name:
            name = attrs.get("id") in page.labels_for and attrs.get("id")
        if not name:
            unnamed.append((tag, attrs))
    assert unnamed == [], unnamed


def test_buttons_built_by_the_script_carry_text():
    text = PAGE.read_text(encoding="utf-8")
    # The ingestion and script buttons are created in JavaScript; each template puts a label inside.
    for template in re.findall(r"`<button[^`]*?</button>`", text):
        inner = re.sub(r"<[^>]+>", "", template)
        assert inner.strip(), template


def test_status_link_is_local():
    assert 'href="/status"' in PAGE.read_text(encoding="utf-8")


def test_every_section_says_where_its_numbers_come_from():
    text = PAGE.read_text(encoding="utf-8")
    sections = re.findall(r'<section id="([^"]+)" class="[^"]*"( data-source="(live|recorded|file)")?>', text)
    assert sections
    missing = [s[0] for s in sections if not s[1] and s[0] != "state"]
    assert missing == [], f"sections without data-source: {missing}"
    assert {s[2] for s in sections if s[2]} == {"live", "recorded", "file"}
    assert "docs/evidence" in text and "RECORDED" in text and "LIVE" in text


def test_controls_that_change_shared_data_carry_one_mark():
    text = PAGE.read_text(encoding="utf-8")
    for button in ("wd-run", "wd-large", "st-run", "sh-run", "as-run", "a-run", "x-reset"):
        assert re.search(rf'<button id="{button}"[^>]* data-mutates[ >]', text), button
    assert "data-mutates data-ingest" in text and "data-mutates data-script" in text
    assert ".mutates::after" in text  # one rule gives them all the same label; Part B hides [data-mutates] with one rule


def test_numbers_the_page_states_about_its_own_scripts_match_the_scripts():
    root = Path(__file__).resolve().parents[2]
    text = PAGE.read_text(encoding="utf-8")
    withdraw = (root / "demo" / "live_withdraw.py").read_text(encoding="utf-8")
    stale = (root / "demo" / "live_stale.py").read_text(encoding="utf-8")
    box = (root / "demo" / "ui" / "dbtools.py").read_text(encoding="utf-8")

    def constant(name, source):
        return re.search(rf"^{name} = (\d+)", source, re.MULTILINE).group(1)

    txns, bound, timeout, cap = constant("TXNS", withdraw), constant("BOUND", stale), constant("TIMEOUT_MS", box), constant("ROW_CAP", box)
    assert f"gives it {txns} transactions" in text
    assert f"declares a {bound} second bound" in text
    assert "raises its own bound to 3600 seconds" in text and "_begin(3600)" in stale
    assert f"stops after {int(timeout) // 1000} seconds" in text
    assert f"at most {cap} rows" in text


def test_the_default_staleness_bound_the_page_states_is_the_one_the_policies_use():
    from adce.compiler.semantics import STALE_DEFAULT_SECONDS

    text = PAGE.read_text(encoding="utf-8")
    assert f"declared bound ({STALE_DEFAULT_SECONDS} s unless the session says otherwise)" in text
