"""Figure previews: parsing untrusted arXiv HTML, the cache, and what reaches the pages."""
import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from weekly_paper_digest.config import load_config
from weekly_paper_digest.site import build, figures
from weekly_paper_digest.site.build import Site, caption_text
from weekly_paper_digest.site.figures import (
    figures_for,
    load_figure_cache,
    parse_figures,
    refresh_figure_cache,
    safe_image_url,
)

UTC = timezone.utc
NOW = datetime(2026, 12, 28, tzinfo=UTC)
PAGE = "https://arxiv.org/html/2612.00001"


def _page(body: str, head: str = "") -> str:
    return f'<html><head>{head}</head><body><article class="ltx_document">{body}</article></body></html>'


def _figure(graphic: str, caption: str = "Figure 1: Overview.", css: str = "ltx_figure") -> str:
    return f'<figure class="{css}">{graphic}<figcaption class="ltx_caption">{caption}</figcaption></figure>'


def _img(src: str, width: int = 600, height: int = 300) -> str:
    return f'<img src="{src}" class="ltx_graphics" width="{width}" height="{height}">'


def _object(data: str) -> str:
    return (f'<object type="image/svg+xml" data="{data}" class="ltx_graphics" style="aspect-ratio:685/311;" '
            f'width="685" height="311"><p>fallback</p></object>')


def test_img_and_svg_object_figures_resolve_against_the_page():
    html = _page(_figure(_img("2612.00001v2/x1.png")) + _figure(_object("2612.00001v2/arch.svg"), "Figure 2: SVG."))
    assert parse_figures(html, PAGE) == [
        {"url": "https://arxiv.org/html/2612.00001v2/x1.png", "width": 600, "height": 300,
         "caption": [["text", "Figure 1: Overview."]]},
        {"url": "https://arxiv.org/html/2612.00001v2/arch.svg", "width": 685, "height": 311,
         "caption": [["text", "Figure 2: SVG."]]},
    ]


def test_base_href_is_used_when_the_page_has_one():
    html = _page(_figure(_img("x1.png")), head='<base href="/html/2612.00001v3/">')
    assert parse_figures(html, PAGE)[0]["url"] == "https://arxiv.org/html/2612.00001v3/x1.png"


def test_only_the_first_three_figures_and_never_tables_or_icons():
    icon = '<object data="logo.svg" class="ltx_graphics" width="11" height="11"></object>'
    html = _page(
        _figure(_img("table.png"), "Table 1", css="ltx_table")
        + _figure(icon + _img("a.png"), f"Figure 1: {_img('in-caption.png')} code.")
        + _figure('<svg class="ltx_picture"><text>inline drawing</text></svg>', "Figure 2: TikZ.")
        + "".join(_figure(_img(f"{n}.png"), f"Figure {n}") for n in "bcd")
    )
    found = parse_figures(html, PAGE)
    assert [f["url"].rsplit("/", 1)[1] for f in found] == ["a.png", "b.png", "c.png"]
    assert found[0]["caption"] == [["text", "Figure 1: code."]]


def test_a_large_image_inside_a_drawing_counts_but_icons_in_it_do_not():
    drawing = ('<svg class="ltx_picture"><g><foreignObject>{}</foreignObject></g><svg/></svg>')
    html = _page(
        _figure(drawing.format(_object("tikz-wrapped.svg")), "Figure 1: Overview.")
        + _figure(drawing.format(_img("robot-icon.png", 120, 120)), "Figure 2: Diagram with icons.")
        + _figure(_img("after.png"), "Figure 3: Plain.")
    )
    assert [f["url"].rsplit("/", 1)[1] for f in parse_figures(html, PAGE)] == ["tikz-wrapped.svg", "after.png"]


def test_an_impossible_declared_size_is_dropped_instead_of_the_figure():
    html = _page(_figure(_img("broken-size.png", 1, 189)) + _figure(_img("dot.png", 3, 3), "Figure 2"))
    found = parse_figures(html, PAGE)
    assert [(f["url"].rsplit("/", 1)[1], f["width"], f["height"]) for f in found] == [("broken-size.png", None, None)]


def test_panels_share_the_parent_caption_but_numbered_figures_side_by_side_stay_separate():
    panels = "".join(_figure(_img(f"{n}.png"), f"({n}) panel", css="ltx_figure ltx_figure_panel") for n in "ab")
    captioned = parse_figures(_page(_figure(f"<div>{panels}</div>", "Figure 1: Both panels.")), PAGE)
    assert [(f["url"][-5:], f["caption"]) for f in captioned] == [("a.png", [["text", "Figure 1: Both panels."]])]
    wrapper = parse_figures(_page(f'<figure class="ltx_figure">{panels}</figure>'), PAGE)
    assert [f["caption"][0][1] for f in wrapper] == ["(a) panel", "(b) panel"]


def test_math_in_a_caption_is_kept_as_tex_and_readable_in_alt():
    caption = ('<span class="ltx_tag">Figure 1: </span>An LLM<math alttext="\\rightarrow"><semantics><mo>→</mo>'
               '<annotation>\\rightarrow</annotation></semantics></math>TTS pipeline at <math alttext="\\lambda_{S}%\n'
               '=0.5"><mi>λ</mi></math>, costs $5<span class="ltx_note"><sup>1</sup><span>a footnote</span></span>.')
    found = parse_figures(_page(_figure(_img("a.png"), caption)), PAGE)[0]["caption"]
    assert found == [
        ["text", "Figure 1: An LLM"], ["math", "\\rightarrow"], ["text", "TTS pipeline at "],
        ["math", "\\lambda_{S}=0.5"], ["text", ", costs $5."],
    ]
    assert caption_text(found) == "Figure 1: An LLM→TTS pipeline at λ_S=0.5, costs $5."


def test_a_long_caption_is_cut_without_breaking_a_formula(monkeypatch):
    monkeypatch.setattr(figures, "MAX_CAPTION_CHARS", 12)
    html = _page(_figure(_img("a.png"), 'abcdefgh <math alttext="\\alpha+\\beta"></math> tail'))
    assert parse_figures(html, PAGE)[0]["caption"] == [["text", "abcdefgh "], ["text", "…"]]


def test_a_page_without_figures():
    assert parse_figures(_page("<p>Only text.</p>"), PAGE) == []


@pytest.mark.parametrize("url", [
    "http://arxiv.org/html/a.png", "https://evil.example/a.png", "https://arxiv.org.evil.example/a.png",
    "https://evilarxiv.org/a.png", "https://user@arxiv.org/a.png", "https://arxiv.org\\@evil.example/a.png",
    "https://arxiv.org:8443/a.png", "javascript:alert(1)", "data:image/png;base64,AAAA", "//arxiv.org/a.png", "",
    None, 7,
])
def test_hostile_image_urls_are_rejected(url):
    assert safe_image_url(url) is None


def test_hostile_sources_in_a_page_never_become_figures():
    sources = [
        "https://evil.example/a.png", "//evil.example/b.png", "javascript:alert(1)", "data:image/svg+xml,<svg>",
        "http://arxiv.org/html/c.png", "\\\\evil.example\\d.png", "https://[broken/e.png",
    ]
    html = _page("".join(_figure(_img(s)) + _figure(_object(s)) for s in sources))
    assert parse_figures(html, PAGE) == []
    hijacked = _page(_figure(_img("x1.png")), head='<base href="https://evil.example/">')
    assert parse_figures(hijacked, PAGE) == []


def test_a_tampered_cache_entry_is_checked_again_when_it_is_read():
    cache = {"2612.00001": {"figures": [
        {"url": "https://evil.example/a.png"}, "junk",
        {"url": "https://arxiv.org/html/a.png", "width": "<b>", "height": -1,
         "caption": [["text", "ok"], ["html", "<b>"], "junk", ["math", 3]]},
    ]}, "2612.00002": "junk"}
    assert figures_for(cache, "arxiv:2612.00001v2") == [
        {"url": "https://arxiv.org/html/a.png", "page": "https://arxiv.org/abs/2612.00001", "width": None,
         "height": None, "caption": [["text", "ok"]]}
    ]
    assert figures_for(cache, "arxiv:2612.00002") == [] == figures_for(cache, "gh:owner/repo")


class _Arxiv:
    """A fake arXiv behind httpx: `pages` maps an id to (status, body) or to an exception."""

    def __init__(self, pages):
        self.pages, self.requests, self.sleeps = pages, [], []

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self._handle))

    def _handle(self, request):
        if request.url.path.startswith("/abs/"):
            return httpx.Response(200, text="<html><body>Abstract page</body></html>")
        arxiv_id = request.url.path.rsplit("/", 1)[1]
        self.requests.append(arxiv_id)
        answer = self.pages.get(arxiv_id, (404, ""))
        if isinstance(answer, Exception):
            raise answer
        if answer[0] == 302:
            return httpx.Response(302, headers={"location": answer[1]})
        return httpx.Response(answer[0], text=answer[1])

    def refresh(self, ids, path, now=NOW, **kwargs):
        kwargs.setdefault("sleep", self.sleeps.append)
        return refresh_figure_cache([f"arxiv:{i}" for i in ids], path, client=self.client(), now=now, **kwargs)


OK_PAGE = (200, _page(_figure(_img("a.png"))))


def test_refresh_saves_figures_waits_between_requests_and_skips_what_is_cached(tmp_path):
    path = tmp_path / "figures.json"
    arxiv = _Arxiv({"2612.00001": OK_PAGE, "2612.00002": (200, _page("<p>text</p>"))})
    arxiv.refresh(["2612.00001", "2612.00002"], path)
    cache = json.loads(path.read_text(encoding="utf-8"))
    assert cache["2612.00001"]["status"] == "ok" and len(cache["2612.00001"]["figures"]) == 1
    assert cache["2612.00002"] == {"status": "ok", "first_tried": "2026-12-28T00:00:00+00:00", "figures": []}
    assert arxiv.sleeps == [figures.REQUEST_INTERVAL_S]
    arxiv.refresh(["2612.00001", "2612.00002"], path)
    assert len(arxiv.requests) == 2
    assert not list(tmp_path.glob("*.tmp"))


def test_a_paper_without_html_is_retried_for_four_weeks_only(tmp_path):
    path = tmp_path / "figures.json"
    arxiv = _Arxiv({})
    for days in (0, 7, 27, 28, 60):
        cache = arxiv.refresh(["2612.00009"], path, now=NOW + timedelta(days=days))
    assert arxiv.requests == ["2612.00009"] * 3
    assert cache["2612.00009"]["status"] == "no_html"
    assert cache["2612.00009"]["first_tried"].startswith("2026-12-28")


NO_HTML_PAGE = "<html><body><h1>No HTML for '1'</h1><p>HTML is not available for the source.</p></body></html>"


@pytest.mark.parametrize("answer", [(302, "https://arxiv.org/abs/2612.00001"), (200, NO_HTML_PAGE)])
def test_an_abstract_redirect_or_the_no_html_page_counts_as_no_html(tmp_path, answer):
    arxiv = _Arxiv({"2612.00001": answer})
    cache = arxiv.refresh(["2612.00001"], tmp_path / "figures.json")
    assert cache["2612.00001"]["status"] == "no_html"


@pytest.mark.parametrize("answer", [
    # A 200 body that stops half way through a figure, with no transport error.
    (200, '<html><body><article class="ltx_document">' + _figure(_img("a.png"))[:-20]),
    (200, "<html><body>Down for maintenance</body></html>"),
    (200, "<html><body>Checking your browser before accessing arxiv.org</body></html>"),
    (302, "https://elsewhere.example/html/2612.00001"),
])
def test_an_odd_or_cut_off_200_is_never_a_final_answer(tmp_path, answer):
    path = tmp_path / "figures.json"
    cache = _Arxiv({"2612.00001": answer}).refresh(["2612.00001"], path)
    assert cache["2612.00001"]["status"] == "failed"
    assert _Arxiv({"2612.00001": OK_PAGE}).refresh(["2612.00001"], path)["2612.00001"]["status"] == "ok"


def test_a_broken_conversion_without_a_document_block_is_still_a_paper_page(tmp_path):
    # arXiv can serve a converted page that holds only the bibliography: no <article> at all.
    page = ('<html><body><div class="ltx_page_main"><div class="ltx_page_content">'
            '<li class="ltx_bibitem">[1] A reference.</li></div></div></body></html>')
    whole = _Arxiv({"2612.00001": (200, page)}).refresh(["2612.00001"], tmp_path / "whole.json")
    assert (whole["2612.00001"]["status"], whole["2612.00001"]["figures"]) == ("ok", [])
    cut = _Arxiv({"2612.00001": (200, page[:-30])}).refresh(["2612.00001"], tmp_path / "cut.json")
    assert cut["2612.00001"]["status"] == "failed"


def test_papers_that_keep_failing_go_to_the_back_and_take_turns(tmp_path):
    path = tmp_path / "figures.json"
    bad = [f"2612.{n:05d}" for n in range(1, 8)]
    good = ["2612.00008", "2612.00009"]
    pages = {**dict.fromkeys(bad, (503, "")), **dict.fromkeys(good, OK_PAGE)}

    def run(week):
        arxiv = _Arxiv(pages)
        arxiv.refresh([*bad, *good], path, now=NOW + timedelta(weeks=week))
        return arxiv.requests

    assert run(0) == bad[:5]                     # the stop after five failures hides the rest
    assert run(1) == [*bad[5:], *good, *bad[:5]]  # untried first, so the good ones are reached
    assert run(2) == bad[:5]                      # all seven failed in the same run, so list order
    assert run(3) == [*bad[5:], *bad[:3]]         # then the two that have waited longest
    cache = json.loads(path.read_text(encoding="utf-8"))
    assert [cache[i]["status"] for i in good] == ["ok", "ok"]


def test_a_failed_retry_keeps_the_no_html_record(tmp_path):
    path = tmp_path / "figures.json"
    _Arxiv({}).refresh(["2612.00001"], path)
    cache = _Arxiv({"2612.00001": (503, "")}).refresh(["2612.00001"], path, now=NOW + timedelta(days=7))
    assert cache["2612.00001"] == {
        "status": "no_html", "figures": [], "first_tried": "2026-12-28T00:00:00+00:00",
        "failed_at": "2027-01-04T00:00:00+00:00",
    }


def test_a_trickling_page_is_abandoned_at_its_time_limit(tmp_path):
    now, reads = [0.0], []

    def trickle():
        for piece in OK_PAGE[1]:   # one byte per network read, ten seconds apart
            now[0] += 10.0
            reads.append(piece)
            yield piece.encode()

    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=trickle())))
    cache = refresh_figure_cache(["arxiv:2612.00001"], tmp_path / "figures.json", client=client,
                                 clock=lambda: now[0])
    assert cache["2612.00001"]["status"] == "failed"
    assert len(reads) == figures.PAGE_TIMEOUT_S / 10.0


def test_redirects_share_the_page_time_limit(tmp_path):
    now, requests = [0.0], []

    def slow_redirect(request):
        requests.append(request.url.path)
        now[0] += 25.0
        return httpx.Response(302, headers={"location": f"/html/2612.00001v{len(requests)}"})

    client = httpx.Client(transport=httpx.MockTransport(slow_redirect))
    refresh_figure_cache(["arxiv:2612.00001"], tmp_path / "figures.json", client=client, clock=lambda: now[0])
    assert len(requests) == 3   # 60 s: the fourth hop is never started


def test_the_wait_between_requests_counts_against_the_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(figures, "MAX_REFRESH_S", 40.0)
    ids = [f"2612.{n:05d}" for n in range(1, 10)]
    arxiv, now, sleeps = _Arxiv(dict.fromkeys(ids, OK_PAGE)), [0.0], []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    cache = arxiv.refresh(ids, tmp_path / "figures.json", clock=lambda: now[0], sleep=sleep)
    assert len(cache) == 3 and sleeps == [15.0, 15.0]   # no third sleep that would end past 40 s


def test_page_requests_use_a_short_read_timeout_and_no_connect_retries(tmp_path, monkeypatch):
    made = []
    real_client = httpx.Client

    def recording_client(**kwargs):
        made.append(kwargs)
        return real_client(transport=httpx.MockTransport(lambda request: httpx.Response(404)))

    monkeypatch.setattr(figures.httpx, "Client", recording_client)
    refresh_figure_cache(["arxiv:2612.00001"], tmp_path / "figures.json")
    assert made[0]["timeout"].read == 15.0 and made[0]["timeout"].connect == 10.0
    assert "transport" not in made[0]   # the default transport does not retry a failed connect


@pytest.mark.parametrize("broken", [
    "<figcaption>Figure 1 unclosed", "<figcaption/>",
])
def test_a_broken_caption_does_not_lose_the_figures_after_it(broken):
    first = f'<figure class="ltx_figure">{_img("a.png")}{broken}</figure>'
    html = _page(first + _figure(_img("b.png"), "Figure 2"))
    assert "b.png" in [f["url"].rsplit("/", 1)[1] for f in parse_figures(html, PAGE)]


def test_a_self_closing_figure_does_not_lose_the_figures_after_it():
    html = _page('<figure class="ltx_figure"/>' + _figure(_img("b.png"), "Figure 2"))
    assert [f["url"].rsplit("/", 1)[1] for f in parse_figures(html, PAGE)] == ["b.png"]


@pytest.mark.parametrize("attrs, size", [
    ('style="aspect-ratio: 16 / 9"', (640, 360)),
    ('width="600" style="aspect-ratio: 16 / 9"', (600, 338)),
    ('style="aspect-ratio:4/3"', (640, 480)),
    ('style="aspect-ratio:1/1"', (640, 640)),
    ('style="aspect-ratio:476/246;"', (476, 246)),
])
def test_a_css_ratio_is_not_judged_as_pixels(attrs, size):
    found = parse_figures(_page(_figure(f'<img src="a.png" {attrs}>')), PAGE)
    assert [(f["width"], f["height"]) for f in found] == [size]


@pytest.mark.parametrize("attrs", ['style="aspect-ratio:11/11;"', 'style="aspect-ratio:28/28"', 'width="11"'])
def test_small_icons_stay_filtered(attrs):
    assert parse_figures(_page(_figure(f'<img src="a.png" {attrs}>')), PAGE) == []


def test_a_width_only_image_in_a_drawing_is_judged_by_its_width():
    drawing = '<svg><foreignObject><img src="{}" width="{}"></foreignObject></svg>'
    html = _page(_figure(drawing.format("icon.png", 120)) + _figure(drawing.format("plot.png", 500), "Figure 2"))
    assert [f["url"].rsplit("/", 1)[1] for f in parse_figures(html, PAGE)] == ["plot.png"]


@pytest.mark.parametrize("attrs", ['data="doc.pdf" type="application/pdf"', 'data="clip.mp4"'])
def test_an_object_that_is_not_an_image_leaves_its_fallback_image(attrs):
    graphic = f'<object {attrs} width="500" height="400">{_img("fallback.png")}</object>'
    assert parse_figures(_page(_figure(graphic)), PAGE)[0]["url"].endswith("/fallback.png")


def test_an_object_without_a_type_is_taken_by_its_extension():
    graphic = '<object data="arch.svg" width="500" height="400"></object>'
    assert parse_figures(_page(_figure(graphic)), PAGE)[0]["url"].endswith("/arch.svg")


def test_impossible_sizes_and_blank_captions_in_the_cache_are_ignored():
    rows = [
        {"url": "https://arxiv.org/html/a.png", "width": True, "height": 300, "caption": [["text", "   "]]},
        {"url": "https://arxiv.org/html/b.png", "width": 20000, "height": 40},
        {"url": "https://arxiv.org/html/c.png", "width": 80, "height": 20000},
    ]
    found = figures_for({"2612.00001": {"figures": rows}}, "arxiv:2612.00001")
    assert [(f["width"], f["height"], f["caption"]) for f in found] == [
        (None, 300, []), (None, None, []), (None, None, []),
    ]
    assert caption_text([["text", "   "]]) == ""


def test_a_table_nested_in_a_figure_is_skipped():
    table = _figure(_img("table.png"), "Table 1", css="ltx_table")
    assert parse_figures(_page(_figure(table, "Figure 1")), PAGE) == []
    html = _page(_figure(table + _img("plot.png"), "Figure 1"))
    assert [f["url"].rsplit("/", 1)[1] for f in parse_figures(html, PAGE)] == ["plot.png"]


def test_a_banner_without_a_caption_gives_way_to_captioned_figures():
    banner = f'<figure class="ltx_figure">{_img("title.png")}</figure>'
    html = _page(banner + "".join(_figure(_img(f"{n}.png"), f"Figure {n}") for n in "123"))
    assert [f["url"].rsplit("/", 1)[1] for f in parse_figures(html, PAGE)] == ["1.png", "2.png", "3.png"]
    assert parse_figures(_page(banner), PAGE)[0]["url"].endswith("/title.png")


def test_a_hidden_thumbnail_gets_no_row_in_the_last_card():
    css = Path("src/weekly_paper_digest/site/static/style.css").read_text(encoding="utf-8")
    assert ":has(> .card-fig:not([hidden]))" in css and ":has(> .card-fig) " not in css


def test_the_command_line_flag_refreshes_before_building(tmp_path, monkeypatch):
    root = _site_root(tmp_path)
    asked = []

    def fake_refresh(item_ids, cache_path):
        asked.append(cache_path)
        return {}

    monkeypatch.setattr(build, "refresh_figure_cache", fake_refresh)
    assert build.main(["--root", str(root), "--out", str(root / "docs")]) == 0
    assert asked == []
    assert build.main(["--root", str(root), "--out", str(root / "docs"), "--refresh-figures"]) == 0
    assert asked == [root / "state" / "figures.json"]


@pytest.mark.parametrize("answer", [httpx.ConnectError("down"), (503, ""), (429, ""), (403, "")])
def test_a_failing_network_keeps_the_good_cache_and_stops_after_a_few_tries(tmp_path, answer):
    path = tmp_path / "figures.json"
    _Arxiv({"2612.00001": OK_PAGE}).refresh(["2612.00001"], path)
    good = path.read_text(encoding="utf-8")
    ids = [f"2612.{n:05d}" for n in range(1, 10)]
    arxiv = _Arxiv(dict.fromkeys(ids, answer))
    cache = arxiv.refresh(ids, path)
    assert len(arxiv.requests) == figures.MAX_CONSECUTIVE_FAILURES
    assert cache["2612.00001"] == json.loads(good)["2612.00001"]
    failed = [entry for key, entry in cache.items() if key != "2612.00001"]
    assert len(failed) == 5 and all(e["status"] == "failed" and e["figures"] == [] for e in failed)


def test_an_unreadable_cache_is_never_overwritten(tmp_path):
    path = tmp_path / "figures.json"
    path.write_text("<<<<<<< merge conflict", encoding="utf-8")
    arxiv = _Arxiv({"2612.00001": OK_PAGE})
    assert arxiv.refresh(["2612.00001"], path) == {} == load_figure_cache(path)
    assert arxiv.requests == [] and path.read_text(encoding="utf-8").startswith("<<<<<<<")


def _site_root(tmp_path: Path) -> Path:
    """The real config and data: the pages must render with the archive as it is."""
    shutil.copy("config.yaml", tmp_path / "config.yaml")
    shutil.copytree("data", tmp_path / "data")
    (tmp_path / "state").mkdir()
    return tmp_path


def test_a_normal_build_shows_cached_figures_escaped_and_touches_no_network(tmp_path, monkeypatch):
    root = _site_root(tmp_path)
    data = sorted((root / "data").glob("*-W*.json"))[-1]
    top = next(r for r in json.loads(data.read_text(encoding="utf-8"))["items"]
               if r["rank"] == 1)
    arxiv_id = "2612.00001"
    run = json.loads(data.read_text(encoding="utf-8"))
    for row in run["items"]:
        if row["id"] == top["id"]:
            row["id"] = f"arxiv:{arxiv_id}"
    data.write_text(json.dumps(run), encoding="utf-8")
    (root / "state" / "figures.json").write_text(json.dumps({arxiv_id: {"status": "ok", "figures": [{
        "url": "https://arxiv.org/html/2612.00001v1/a.png", "width": 600, "height": 300,
        "caption": [["text", 'Figure 1: <script>alert("x")</script> '], ["math", "a<b"]],
    }, {"url": "https://arxiv.org/html/2612.00001v1/bare.png", "caption": []}]}}), encoding="utf-8")

    def no_network(*args, **kwargs):
        raise AssertionError("a normal build must not use the network")

    monkeypatch.setattr(httpx.Client, "send", no_network)
    site = Site(load_config(root / "config.yaml"), root, root / "docs")
    site.build()
    slug = next(i["slug"] for i in site.items if i["id"] == f"arxiv:{arxiv_id}")
    paper = (root / "docs" / "items" / f"{slug}.html").read_text(encoding="utf-8")
    assert 'src="https://arxiv.org/html/2612.00001v1/a.png"' in paper
    assert 'width="600" height="300" loading="lazy"' in paper
    assert f'class="fig-link" href="https://arxiv.org/abs/{arxiv_id}"' in paper
    assert "<script>alert" not in paper and "&lt;script&gt;alert" in paper
    assert '<span class="math inline">a&lt;b</span>' in paper
    assert paper.index("KEY TAKEAWAY") < paper.index('class="fig-strip"') < paper.index('id="sec-summary"')
    assert paper.count("data-figure>") == 2
    assert paper.count("onerror=\"this.closest('[data-figure]').hidden = true\"") == 2
    assert 'bare.png" alt="Figure from ' in paper and 'width="640" height="360"' in paper
    home = (root / "docs" / "index.html").read_text(encoding="utf-8")
    assert home.count('class="card-fig"') == 1
    week = (root / "docs" / "digest" / f"{data.stem}.html").read_text(encoding="utf-8")
    assert 'class="card-fig"' not in week   # thumbnails are for the home page only
