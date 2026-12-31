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
    # (The favicon is an inline SVG data URI, which makes no request.)
    assert not re.search(r"""<(script|img|iframe|link)[^>]+(src|href)=["'](?!/|#|data:image/svg\+xml,)""", text)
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
    assert "Live, read" in text and "Recorded" in text and "bench/evidence" in text


def test_controls_that_change_shared_data_carry_one_mark():
    text = PAGE.read_text(encoding="utf-8")
    for button in ("wd-run", "wd-large", "st-run", "sh-run", "as-run", "a-run", "x-reset"):
        assert re.search(rf'<button id="{button}"[^>]* data-mutates[ >]', text), button
    assert "data-mutates data-ingest" in text and "data-mutates data-script" in text
    assert ".mutates::after" in text  # one rule gives them all the same label; Part B hides [data-mutates] with one rule


def test_numbers_the_page_states_about_its_own_scripts_match_the_scripts():
    root = Path(__file__).resolve().parents[2]
    text = PAGE.read_text(encoding="utf-8")
    withdraw = (root / "demo" / "panels" / "live_withdraw.py").read_text(encoding="utf-8")
    stale = (root / "demo" / "panels" / "live_stale.py").read_text(encoding="utf-8")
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


# ---------------------------------------------------------------- Part C amendment: the hero and the withdrawal story

def region(start_marker, end_marker):
    text = PAGE.read_text(encoding="utf-8")
    start = text.index(start_marker)
    return text[start : text.index(end_marker, start)]


def hero():
    return region('<header id="overview"', "</header>")


def story(name):
    text = PAGE.read_text(encoding="utf-8")
    start = text.index(f'<div class="story" id="{name}">')
    markers = ("\n  <h2 class=\"part\"", "\n  <div class=\"story\"")
    after_tabs = text.index("</h2>", start)
    ends = [text.find(m, after_tabs) for m in markers]
    return text[start : min(e for e in ends if e > 0)]


REDONE = {"lifecycle": ["withdraw", "stale", "shred", "asof"], "proof": ["verifier", "attacks", "seal", "ask", "browse"],
          "integrity": ["ingest", "audit"]}


class Words(HTMLParser):
    """Words a reader sees in a demo before its first control, outside details and stamps."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.words, self.done, self.skip, self.depth_skip = 0, False, 0, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("button", "select", "textarea", "input"):
            self.done = True
        if tag in ("details", "script", "style", "svg", "table") or "stamp" in (a.get("class") or ""):
            self.skip += 1
            self.depth_skip.append(tag)

    def handle_endtag(self, tag):
        if self.depth_skip and self.depth_skip[-1] == tag:
            self.depth_skip.pop()
            self.skip -= 1

    def handle_data(self, data):
        if not self.done and not self.skip:
            self.words += len(data.split())


def test_the_hero_and_the_redone_stories_carry_none_of_the_template_copy():
    for part in (hero(), *(story(n) for n in REDONE)):
        for forbidden in ("What this shows", "What to do", 'class="tag try"', "Try it"):
            assert forbidden not in part, forbidden


def test_each_demo_has_a_short_title_one_sentence_and_at_most_25_words_before_its_first_control():
    for name, panels in REDONE.items():
        text = story(name)
        assert re.findall(r'<section id="(\w+)" class="tabpanel"', text) == panels
        for demo in panels:
            body = re.search(rf'<section id="{demo}" class="tabpanel".*?</section>', text, re.DOTALL).group(0)
            title = re.search(r"<h3>(.*?)</h3>", body).group(1)
            assert ":" not in title and len(title.split()) <= 6, title
            assert len(re.findall(r'class="shows"', body)) == 1
            counter = Words()
            counter.feed(body)
            assert counter.words <= 25, (demo, counter.words)
            assert len(re.findall(r'<details class="more"', body)) == 1 and '<details class="more" open' not in body
            # one primary action: one button before the details is not marked quiet (a choice set uses radios)
            controls = body[: body.index('<details class="more"')]
            buttons = re.findall(r"<button ([^>]*)>", controls)
            if 'id="ingest-buttons"' not in controls:  # the ingestion buttons are built by the script, one primary among them
                assert sum('class="quiet' not in b for b in buttons) == 1, (demo, buttons)


def test_attacks_are_a_choice_set_and_the_sql_box_defaults_to_preview():
    text = PAGE.read_text(encoding="utf-8")
    attacks = re.search(r'<section id="attacks".*?</section>', text, re.DOTALL).group(0)
    assert len(re.findall(r'<input type="radio" id="at-[\w-]+" name="attack"', attacks)) == 5
    assert "data-attack" not in text and attacks.count("checked") == 1
    ask = re.search(r'<section id="ask".*?</section>', text, re.DOTALL).group(0)
    assert re.search(r'id="x-mode-preview" name="x-mode" value="preview" checked', ask)
    assert 'id="x-mode-apply" name="x-mode" value="apply" checked' not in ask
    assert 'id="x-chips"' in ask and "confirm(" in text  # example chips; Apply for real asks first
    # the reset control is behind the details, not in the main controls
    assert ask.index('id="x-reset"') > ask.index('<details class="more"')


def test_the_verifier_shows_the_policy_before_and_after_with_the_counterexample():
    text = PAGE.read_text(encoding="utf-8")
    assert 'class="beforeafter"' in text and 'class="cx"' in text and "Show all ${d.clauses.length} clauses" in text


def test_the_navigation_is_four_stories_plus_evidence_and_reference_with_distinct_icons_and_none_on_demos():
    nav = re.search(r'<nav id="nav".*?</nav>', PAGE.read_text(encoding="utf-8"), re.DOTALL).group(0)
    groups = re.findall(r'<div class="group" data-group="(\w+)"', nav)
    assert groups == ["lifecycle", "proof", "integrity", "scale", "evidence", "reference"]
    assert re.findall(r'<ul id="n-proof" hidden>(.*?)</ul>', nav)[0].count("<li>") == 5
    icons = re.findall(r'<use href="(#i-\w+)"', nav)
    assert len(icons) == len(set(icons)) == len(groups)
    for demos in re.findall(r"<ul id=\"n-\w+\" hidden>(.*?)</ul>", nav, re.DOTALL):
        assert "<svg" not in demos
    assert 'aria-expanded' in nav and 'id="crumb"' in nav


def test_the_font_is_self_hosted_with_its_licence_and_the_page_asks_for_nothing_elsewhere():
    ui = PAGE.parent
    text = PAGE.read_text(encoding="utf-8")
    for weight in ("400", "700"):
        assert f"/fonts/atkinson-hyperlegible-latin-{weight}-normal.woff2" in text
        assert (ui / "fonts" / f"atkinson-hyperlegible-latin-{weight}-normal.woff2").stat().st_size > 10000
    assert "SIL OPEN FONT LICENSE" in (ui / "fonts" / "OFL.txt").read_text(encoding="utf-8").upper()
    assert "@fontsource/atkinson-hyperlegible" in (ui / "fonts" / "NOTICE.md").read_text(encoding="utf-8")
    assert "Atkinson Hyperlegible Next" not in text and "Hyperlegible Mono" not in text


def test_no_inline_event_handlers_so_a_strict_csp_stays_possible():
    assert not re.search(r"\son[a-z]+=[\"']", PAGE.read_text(encoding="utf-8"))


def test_every_run_link_the_page_documents_is_still_handled():
    text = PAGE.read_text(encoding="utf-8")
    for key in ("withdraw", "verifier", "ingest", "audit", "scale", "stale", "seal", "asof", "shred", "browse", "sql"):
        assert f'what === "{key}"' in text, key
    assert "showTab(" in text and "revealResult(" in text


def test_details_state_is_remembered_in_guarded_storage():
    text = PAGE.read_text(encoding="utf-8")
    assert "localStorage.getItem" in text and "localStorage.setItem" in text
    assert text.count("storage unavailable") >= 2  # each access sits in try/catch


def test_the_audit_chain_is_shown_as_linked_blocks_with_the_tampered_one_marked_and_the_live_chain_valid_on_load():
    text = PAGE.read_text(encoding="utf-8")
    assert 'class="chain"' in text and "function tamperedChain" in text and "function liveChain" in text
    assert '".block.bad"' not in text and ".block.bad {" in text  # the highlighted state exists
    assert 'id="a-live"' in text and '"/api/chain"' in text
    # state is a word as well as a colour
    for word in ("not reached", "contents no longer match its hash", "prev does not match the entry before", "valid, edited"):
        assert word in text


def test_the_scale_story_has_two_short_demos_and_an_inline_chart_instead_of_stat_tiles():
    text = PAGE.read_text(encoding="utf-8")
    part = story("scale-story")
    for demo in ("overhead", "scale"):
        body = re.search(rf'<section id="{demo}" class="demo".*?</section>', part, re.DOTALL).group(0)
        counter = Words()
        counter.feed(body)
        assert counter.words <= 25, (demo, counter.words)
        assert body.count('<details class="more"') == 1 and ":" not in re.search(r"<h3>(.*?)</h3>", body).group(1)
    assert "function overheadChart" in text and 'role="img"' in text
    assert 'class="pair"' not in text and "13.70x" not in text  # the big tiles are gone
    # recorded, with date and commit, for both seeds
    assert "(default seed)" in text and "(large seed)" in text and "Recorded ${date(bench.path)}" in text


def test_result_tables_over_five_rows_offer_the_rest_behind_a_control():
    text = PAGE.read_text(encoding="utf-8")
    assert "function limitRows" in text and "Show all ${rows.length} rows" in text
    for call in ('limitRows($("#s-out"))', "limitRows(out)", 'limitRows($("#b-out"))'):
        assert call in text, call


def test_status_is_a_built_measured_cut_table_that_agrees_with_the_status_document():
    text = PAGE.read_text(encoding="utf-8")
    table = re.search(r'<table class="status">.*?</table>', text, re.DOTALL).group(0)
    assert [h for h in re.findall(r'<th scope="row">(\w+)</th>', table)] == ["Built", "Measured", "Cut"]
    status = (PAGE.parents[2] / "docs" / "STATUS.md").read_text(encoding="utf-8")
    for token in ("28 policies", "20 of 20", "120 of 120", "F4", "compile queue", "arm 4", "E5 complexity sweep"):
        assert token in status, token
    for claim in ("28 policies", "20 of 20", "120 of 120", "F4", "compile queue", "arm 4", "E5 complexity sweep"):
        assert claim in table, claim
    cut = table[table.index(">Cut<") :]
    assert cut.count("<li>") == 4 and all(":" in li for li in re.findall(r"<li>(.*?)</li>", cut))  # each cut has its one-line reason


def test_the_attack_matrix_is_a_coloured_grid_with_the_full_table_collapsed():
    text = PAGE.read_text(encoding="utf-8")
    assert 'class="e1grid"' in text and "`${d.passed}/${d.total} passed`" in text
    assert 'id="d-e1"' in text and "Full table, ${d.total} cells" in text
    for state in ("blocked", "visible", "failed"):
        assert f"table.e1grid td.{state}" in text  # colour for state only, with the word in the cell


def test_preliminary_single_machine_is_said_once_in_the_methodology_note_and_reference_is_collapsed():
    text = PAGE.read_text(encoding="utf-8")
    assert len(re.findall(r"[Pp]reliminary", text)) == 1 and "Preliminary, single machine" in text
    assert re.search(r'<details class="more" id="scripts"', text) and 'id="d-method"' in text
    assert "What this shows" not in text and "What to do" not in text and 'class="tag try"' not in text and ">Try it<" not in text
    assert "Evidence, read only" not in text


def test_a_link_to_a_demo_inside_collapsed_details_opens_it():
    text = PAGE.read_text(encoding="utf-8")
    assert "revealResult(id)" in text and "else if (id && document.getElementById(id))" in text


def test_every_demo_on_the_page_has_at_most_25_words_before_its_first_control():
    text = PAGE.read_text(encoding="utf-8")
    sections = re.findall(r'<section id="(\w+)" class="(?:tabpanel|demo)"[^>]*>(.*?)</section>', text, re.DOTALL)
    ids = [i for i, _ in sections]
    assert ids == ["withdraw", "stale", "shred", "asof", "verifier", "attacks", "seal", "ask", "browse", "ingest", "audit",
                   "overhead", "scale", "status", "results", "e1"], ids
    for demo, body in sections:
        counter = Words()
        counter.feed(re.sub(r'<div class="result".*?</div>', "", body, flags=re.DOTALL))
        assert counter.words <= 25, (demo, counter.words)
        title = re.search(r"<h3>(.*?)</h3>", body).group(1)
        assert ":" not in title and len(title.split()) <= 6, title


def test_the_scale_chart_never_joins_different_queries_and_shows_the_absolute_times_or_says_they_are_missing():
    text = PAGE.read_text(encoding="utf-8")
    chart = text[text.index("function overheadChart") : text.index("let overheadWidth")]
    assert "<polyline" not in chart  # the old line through every point of a seed is gone
    assert chart.count('class="line"') == 1  # one connector, drawn inside the loop over query types
    assert "types.forEach((q) => {" in chart and "different queries are never joined" in chart
    # each point carries its ratio and its two medians, from the recorded fields; nothing is filled in
    assert "baseline_median_ms" in text and "adce_median_ms" in text and "p.ratio.toFixed(1)" in chart
    assert "times not recorded" in chart and 'not recorded</td>' in text
    # How it works carries the two sentences about per-row cost and the future work
    assert "Overhead is per row read, because the policy runs once for every row, so analytic full scans are the worst case." in text
    assert "A per-statement precomputed allowed-lineage set is future work, because any change to the policy" in text


def test_the_scale_chart_labels_sit_beside_their_points_without_leader_lines_and_a_table_gives_the_precise_numbers():
    text = PAGE.read_text(encoding="utf-8")
    chart = text[text.index("function overheadChart") : text.index("let overheadWidth")]
    assert "leader" not in chart and ".leader" not in text  # no leader lines at all: a label is beside its own point
    # the query's name is at the end of its line (the right side of the large-seed point); on a phone letters stand for the names
    assert 'class="qname" x="${(l.x + 12).toFixed(1)}"' in chart and 'LETTER[p.q]' in chart
    # the table: query by seed, with rows read, median without, median with and ratio, from the same recorded fields as the chart
    table = chart[chart.index("function overheadTable") :]
    for header in ("rows read", "without ms", "with ms", "ratio", "Default seed", "Large seed"):
        assert header in table, header
    for field in ("p.rows", "p.without", "p.withE", "p.ratio"):
        assert field in table, field
    assert "overheadTable(types, pt," in chart and "the table is the precise version" in chart


def test_chart_labels_use_the_words_default_and_large_and_circles_are_drawn_inside_the_squares():
    text = PAGE.read_text(encoding="utf-8")
    chart = text[text.index("function overheadChart") : text.index("let overheadWidth")]
    assert "●" not in chart and "□" not in chart and "■" not in chart  # no glyph standing for a seed inside a label
    assert '${word ? p.seed + " " : ""}' in chart and "<tspan class=\"val\">${p.seed} " in chart  # "large 1.1x", "default 13.7x"
    # the large-seed squares are drawn first and larger; the default-seed circles go on top, inside them where the two coincide
    assert chart.index("squares first") < chart.index("then circles on top")
    assert 'width="14" height="14"' in chart and 'r="4.5"' in chart
    # the table under the chart is there for both seeds
    assert "overheadTable(types, pt," in chart and "Default seed" in chart and "Large seed" in chart
