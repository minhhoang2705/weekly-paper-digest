from __future__ import annotations

import json
import re
from pathlib import Path

from weekly_paper_digest.site.build import markdown, plain_tex, repair_tex, tex
from weekly_paper_digest.site.radar import AXES, radar_svg


def test_currency_stays_plain_while_digit_starting_formulas_render():
    folivox = "Chi phí khoảng $0.8 mỗi giờ audio tại thời điểm tháng 10/2026 (~$8 cho cuốn sách 10 giờ)."
    html_folivox = str(markdown(folivox))
    assert "class=\"math" not in html_folivox
    assert "$0.8 mỗi giờ" in html_folivox and "(~$8 cho" in html_folivox

    sakura = "OpenRouter: ~$0.003 mỗi lượt hội thoại (~$0.08/giờ chat văn bản, ~$0.31–0.36/giờ voice)."
    assert "class=\"math" not in str(markdown(sakura))

    amika = "chi phí khoảng $1.50–$5/tháng) hoặc LLM kích thước $\\ge 8\\text{B}$"
    html_amika = str(markdown(amika))
    assert "$1.50–$5/tháng" in html_amika
    assert '<span class="math inline">\\ge 8\\text{B}</span>' in html_amika

    # Digit-starting real formulas still render as math.
    for formula in (r"$5\times10^{-5}$", r"$0.1\|S-Y\|$", r"$12\log_2(F_i/F_{i-1})$", r"$0.91$", r"$2048$"):
        assert '<span class="math inline">' in str(markdown(f"lr = {formula}."))


def test_plain_tex_strips_dollars_and_converts_greek_symbols():
    assert plain_tex(r"$τ$-Multilingual") == "τ-Multilingual"
    assert plain_tex(r"$\mu$-Bench") == "μ-Bench"
    assert plain_tex(r"$\pi$-net with $\beta=0.2$ and $x$-prediction") == "π-net with β=0.2 and x-prediction"
    assert plain_tex(r"from $5 to $10") == "from $5 to $10"
    assert plain_tex(r"$\href{https://example.com}{MultiTalkPT}$") == "MultiTalkPT"


def test_radar_tooltip_uses_plain_tex_without_raw_dollars():
    svg = str(radar_svg({a: 4 for a in AXES}, {"technical": r"Ràng buộc $\beta=0.2$ và $\tau$-Voice"}))
    assert "$" not in svg
    assert "β=0.2" in svg and "τ-Voice" in svg


def test_repair_tex_wraps_bare_llm_tex_and_normalizes_percent_and_endash():
    assert r"($\lambda_{dur}=1.0$)" in repair_tex(r"thêm $R_{dur}$ (\lambda_{dur}=1.0) giảm lỗi")
    assert r"TTS$\rightarrow$VC" in repair_tex(r"cascade TTS\(\rightarrow\)VC")
    assert r"$\tau$-Voice" in repair_tex(r"trên \tau-Voice đạt 65%")
    assert r"$F_{\downarrow} = 97.21\%$" in repair_tex(r"$F_{\downarrow} = 97.21%$")
    assert r"$q_1\text{--}q_{15}$" in repair_tex("$q_1\u2013q_{15}$")
    # Code spans and Windows file paths stay untouched.
    assert r"`<answer> c_{i,y_i} </answer>`" in repair_tex(r"sinh `<answer> c_{i,y_i} </answer>`")
    assert r"scripts\kur.ps1" in repair_tex(r"(run scripts\kur.ps1)")


def test_href_converted_to_safe_link_in_both_markdown_and_tex():
    raw = r"Dataset ($\href{https://huggingface.co/datasets/MultiTalk/MultiTalkPT}{MultiTalkPT}$)"
    html_tex = str(tex(raw))
    assert r"\href" not in html_tex
    assert 'href="https://huggingface.co/datasets/MultiTalk/MultiTalkPT"' in html_tex
    assert ">MultiTalkPT</a>" in html_tex

    html_md = str(markdown(raw))
    assert r"\href" not in html_md
    assert 'href="https://huggingface.co/datasets/MultiTalk/MultiTalkPT"' in html_md

    # Unsafe schemes never become links.
    bad = r"$\href{javascript:alert(1)}{evil}$"
    assert "javascript:" not in str(tex(bad))
    assert "javascript:" not in str(markdown(bad))


def test_inline_double_dollar_leaves_no_stray_dollars():
    html = str(markdown(r"tất cả các tầng: $$L_{TA} = \frac{1}{N} \sum_i x_i$$"))
    assert '<span class="math block">L_{TA} = \\frac{1}{N} \\sum_i x_i</span>' in html
    assert "$<span" not in html


def test_built_docs_have_clean_titles_radar_search_and_math_spans():
    docs = Path(__file__).resolve().parents[1] / "docs"
    if not (docs / "items").exists():
        return
    math_re = re.compile(r'<(span|div)\s+class="math\s+(inline|block)">([\s\S]*?)</\1>')
    viet_re = re.compile(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", re.I)
    text_cmd_re = re.compile(r"\\(?:text|mathrm|mathbf|mathcal|mathbb|mathit|operatorname)\{[^{}]*\}")

    for page in sorted((docs / "items").glob("*.html")):
        html = page.read_text(encoding="utf-8")
        title = re.search(r"<title>([\s\S]*?)</title>", html)
        assert title and not re.search(r"\$[^$\n]+\$", title.group(1)), f"Raw $ in <title>: {page.name}"
        for tip in re.findall(r'<text class="radar-label"[\s\S]*?<title>([\s\S]*?)</title>', html):
            assert not re.search(r"\$[^$\n]+\$", tip), f"Raw $ in radar tooltip: {page.name}"
        for _, _, body in math_re.findall(html):
            assert r"\href{" not in body, f"\\href left in math span: {page.name}"
            assert not re.search(r"(?<!\\)%", body), f"Unescaped % in math span: {page.name}: {body}"
            assert "\u2013" not in body and "\u2014" not in body, f"En/em-dash in math span: {page.name}: {body}"
            assert not viet_re.search(text_cmd_re.sub("", body)), f"Bare Vietnamese in math span: {page.name}: {body}"

    search_idx = json.loads((docs / "assets/search-index.json").read_text(encoding="utf-8"))
    for entry in search_idx:
        assert not re.search(r"\$[^$]+\$", entry.get("title", "")), f"Raw $ in search-index: {entry}"


def test_inline_md_renders_bold_code_and_math_without_raw_asterisks() -> None:
    from weekly_paper_digest.site.build import inline_md, plain_tex

    html = str(inline_md(r"**LFM3** dùng `LiquidCodec` với $87\times$ CPU."))
    assert "<strong>LFM3</strong>" in html
    assert "<code>LiquidCodec</code>" in html
    assert "**" not in html
    assert "<p>" not in html
    assert 'class="math' in html
    assert plain_tex(r"**LFM3** và `CosyVoice2` đạt $87\times$") == "LFM3 và CosyVoice2 đạt 87×"
