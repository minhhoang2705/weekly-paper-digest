// Side-by-side Paper Comparison with Overlaid 5-Axis SVG Radar Chart.
(() => {
  const root = document.querySelector("[data-compare-root]");
  const stage = document.querySelector("[data-compare-stage]");
  if (!root || !stage) return;

  const base = document.documentElement.dataset.base || "";
  const slots = [...document.querySelectorAll("[data-compare-slot]")];
  const presetBtn = document.querySelector("[data-compare-preset]");
  const copyMdBtn = document.querySelector("[data-compare-copy-md]");

  const AXES = ["novelty", "technical", "evidence", "impact", "credibility"];
  const AXIS_LABELS = { novelty: "Novelty", technical: "Technical", evidence: "Evidence", impact: "Impact", credibility: "Credibility" };
  const SERIES_COLORS = [
    { stroke: "var(--accent)", fill: "var(--accent-fill)", cls: "compare-dot-0" },
    { stroke: "var(--topic-speech-llm)", fill: "color-mix(in oklch, var(--topic-speech-llm) 18%, transparent)", cls: "compare-dot-1" },
    { stroke: "var(--pro)", fill: "color-mix(in oklch, var(--pro) 18%, transparent)", cls: "compare-dot-2" },
  ];

  const esc = (s) => String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  let items = [];
  let bySlug = new Map();
  let selectedSlugs = ["", "", ""];

  const syncUrl = () => {
    const active = selectedSlugs.filter(Boolean);
    const url = active.length ? `${window.location.pathname}?ids=${active.map(encodeURIComponent).join(",")}` : window.location.pathname;
    try { window.history.replaceState(null, "", url); } catch {}
  };

  const buildOverlaidRadar = (picked) => {
    const cx = 160, cy = 150, R = 96;
    const pt = (i, val) => {
      const ang = (2 * Math.PI * i) / 5 - Math.PI / 2;
      const r = (Math.max(0, Math.min(5, Number(val || 0))) / 5) * R;
      return [cx + r * Math.cos(ang), cy + r * Math.sin(ang)];
    };

    let rings = "";
    for (const lvl of [1, 2, 3, 4, 5]) {
      const pts = AXES.map((_, i) => pt(i, lvl).map((v) => v.toFixed(1)).join(",")).join(" ");
      rings += `<polygon class="radar-grid" points="${pts}" />`;
    }
    let spokes = "";
    let labels = "";
    AXES.forEach((ax, i) => {
      const [x, y] = pt(i, 5);
      spokes += `<line class="radar-grid" x1="${cx}" y1="${cy}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}" />`;
      const [lx, ly] = pt(i, 6.25);
      const anchor = Math.abs(lx - cx) < 10 ? "middle" : lx > cx ? "start" : "end";
      const dy = ly > cy + 45 ? 11 : (ly < cy - 45 ? -2 : 4);
      labels += `<text class="radar-label" x="${lx.toFixed(1)}" y="${(ly + dy).toFixed(1)}" text-anchor="${anchor}">${AXIS_LABELS[ax]}</text>`;
    });

    let polys = "";
    picked.forEach((it, idx) => {
      const style = SERIES_COLORS[idx % SERIES_COLORS.length];
      const coords = AXES.map((ax, i) => pt(i, it.scores?.[ax] || 0));
      const ptsStr = coords.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
      polys += `<polygon points="${ptsStr}" fill="${style.fill}" stroke="${style.stroke}" stroke-width="2.2" stroke-linejoin="round" />`;
      coords.forEach(([x, y], i) => {
        polys += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.5" fill="${style.stroke}" stroke="var(--surface-sunken)" stroke-width="1.4"><title>${esc(it.title)} — ${AXIS_LABELS[AXES[i]]}: ${it.scores?.[AXES[i]] ?? 0}/5</title></circle>`;
      });
    });

    return `<svg class="compare-radar-svg" viewBox="0 0 320 304" role="img" aria-label="Overlaid 5-axis radar comparison">${rings}${spokes}${polys}${labels}</svg>`;
  };

  const render = () => {
    const picked = selectedSlugs.map((s) => bySlug.get(s)).filter(Boolean);
    slots.forEach((sel, idx) => { sel.value = selectedSlugs[idx] || ""; });
    syncUrl();

    if (!picked.length) {
      stage.innerHTML = `<div class="empty-block"><p>Select at least 2 papers above (or click <strong>Latest Top 3</strong>) to compare them side by side.</p></div>`;
      return;
    }

    const colStyle = `grid-template-columns: 168px repeat(${picked.length}, minmax(0, 1fr))`;

    const scoreRows = [
      { label: "Total Score", vals: picked.map((p) => Number(p.total)), fmt: (v) => `${v.toFixed(1)} / 100` },
      ...AXES.map((ax) => ({
        label: AXIS_LABELS[ax],
        vals: picked.map((p) => Number(p.scores?.[ax] || 0)),
        fmt: (v) => `${v} / 5`,
      })),
    ];

    const scoreTableHtml = scoreRows
      .map((r) => {
        const best = Math.max(...r.vals);
        const cells = r.vals
          .map((v) => `<td class="num${v === best && picked.length > 1 ? " is-best" : ""}">${r.fmt(v)}</td>`)
          .join("");
        return `<tr><th>${r.label}</th>${cells}</tr>`;
      })
      .join("");

    const headCols = picked
      .map((p, idx) => {
        const short = p.title.length > 48 ? `${p.title.slice(0, 47)}…` : p.title;
        return `<th><span class="compare-dot compare-dot-${idx}"></span><a href="${base}items/${esc(p.slug)}.html">${esc(short)}</a></th>`;
      })
      .join("");

    const rowBlock = (label, renderFn) => `
      <div class="cmp-row" style="${colStyle}">
        <div class="cmp-label">${label}</div>
        ${picked.map((p, idx) => `<div class="cmp-cell">${renderFn(p, idx)}</div>`).join("")}
      </div>`;

    const listHtml = (arr, cls = "") =>
      arr && arr.length ? `<ul class="cmp-ul ${cls}">${arr.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `<span class="muted">—</span>`;

    stage.innerHTML = `
      <section class="compare-overview">
        <div class="compare-radar-box">
          <span class="dossier-kicker">5-AXIS OVERLAY</span>
          ${buildOverlaidRadar(picked)}
          <div class="compare-radar-legend">
            ${picked.map((p, idx) => `<span class="compare-leg-item"><span class="compare-dot compare-dot-${idx}"></span>${esc(p.title.slice(0, 40))}${p.title.length > 40 ? "…" : ""}</span>`).join("")}
          </div>
        </div>
        <div class="compare-scores-box">
          <span class="dossier-kicker">SCORE MATRIX</span>
          <table class="compare-score-table">
            <thead><tr><th>Dimension</th>${headCols}</tr></thead>
            <tbody>${scoreTableHtml}</tbody>
          </table>
        </div>
      </section>

      <section class="compare-matrix" aria-label="Detailed side-by-side comparison">
        <div class="cmp-row cmp-row-head" style="${colStyle}">
          <div class="cmp-label">PAPER</div>
          ${picked.map((p, idx) => `
            <div class="cmp-cell">
              <div class="cmp-head-meta">
                <span class="compare-dot compare-dot-${idx}"></span>
                <span class="mono-tag num">${esc(p.week)}</span>
                ${p.rank ? `<span class="rank-inline num">TOP ${esc(p.rank)}</span>` : ""}
                <span class="topic-label topic-fg-${esc((p.topic || "other").toLowerCase().replace(/\s+/g, "-"))}">${esc(p.topic_label || p.topic)}</span>
              </div>
              <h2 class="cmp-paper-title"><a href="${base}items/${esc(p.slug)}.html">${esc(p.title)}</a></h2>
              <p class="cmp-authors">${esc(p.published)}${p.authors ? ` · ${esc(p.authors)}` : ""}</p>
            </div>`).join("")}
        </div>
        ${rowBlock("LINKS & CODE", (p) => `
          <div class="cmp-links">
            <a class="chip-act" href="${base}items/${esc(p.slug)}.html">Full analysis</a>
            <a class="chip-act" href="${esc(p.url)}" target="_blank" rel="noopener">Source ↗</a>
            ${p.pdf_url ? `<a class="chip-act" href="${esc(p.pdf_url)}" target="_blank" rel="noopener">PDF ↗</a>` : ""}
            ${p.code_url ? `<a class="chip-act is-code" href="${esc(p.code_url)}" target="_blank" rel="noopener">Code ↗</a>` : ""}
            <a class="chip-act" href="${base}graph.html?focus=${esc(p.slug)}">Graph</a>
          </div>`)}
        ${rowBlock("TAGS & BENCHMARKS", (p) =>
          p.tags?.length
            ? `<div class="cmp-tags">${p.tags.map((t) => `<a class="mini-tag" href="${base}feed.html?tag=${encodeURIComponent(t)}">${esc(t)}</a>`).join("")}</div>`
            : `<span class="muted">—</span>`
        )}
        ${rowBlock("KEY TAKEAWAY", (p) => `<p class="cmp-prose">${esc(p.tldr || "—")}</p>`)}
        ${rowBlock("METHODOLOGY", (p) => `<p class="cmp-prose">${esc(p.method || "—")}</p>`)}
        ${rowBlock("SETUP", (p) => `<p class="cmp-prose">${esc(p.setup || "—")}</p>`)}
        ${rowBlock("KEY RESULTS", (p) => listHtml(p.results))}
        ${rowBlock("STRENGTHS", (p) => listHtml(p.strengths, "is-pro"))}
        ${rowBlock("WEAKNESSES", (p) => listHtml(p.weaknesses, "is-con"))}
        ${rowBlock("TAKEAWAYS", (p) => `<p class="cmp-prose">${esc(p.takeaways || "—")}</p>`)}
      </section>`;
  };

  const toMarkdownTable = () => {
    const picked = selectedSlugs.map((s) => bySlug.get(s)).filter(Boolean);
    if (!picked.length) return "";
    const clean = (s) => String(s || "—").replace(/\|/g, "\\|").replace(/\s+/g, " ").trim();
    const header = `| Dimension | ${picked.map((p) => clean(p.title)).join(" | ")} |`;
    const sep = `|---|${picked.map(() => "---").join("|")}|`;
    const rows = [
      ["Week / Topic", ...picked.map((p) => `${p.week} · ${p.topic_label || p.topic}`)],
      ["Total Score", ...picked.map((p) => `${p.total.toFixed(1)}/100`)],
      ...AXES.map((ax) => [AXIS_LABELS[ax], ...picked.map((p) => `${p.scores?.[ax] ?? "-"}/5`)]),
      ["Key Takeaway", ...picked.map((p) => clean(p.tldr))],
      ["Strengths", ...picked.map((p) => clean((p.strengths || []).join("; ")))],
      ["Weaknesses", ...picked.map((p) => clean((p.weaknesses || []).join("; ")))],
      ["Links", ...picked.map((p) => `[Source](${p.url})${p.code_url ? ` · [Code](${p.code_url})` : ""}`)],
    ];
    return [header, sep, ...rows.map((r) => `| ${r.join(" | ")} |`)].join("\n");
  };

  for (const sel of slots) {
    sel.addEventListener("change", () => {
      const idx = Number(sel.dataset.compareSlot);
      selectedSlugs[idx] = sel.value;
      render();
    });
  }

  presetBtn?.addEventListener("click", () => {
    const defaults = (root.dataset.defaultIds || "").split(",").filter(Boolean);
    selectedSlugs = [defaults[0] || "", defaults[1] || "", defaults[2] || ""];
    render();
  });

  copyMdBtn?.addEventListener("click", async () => {
    const md = toMarkdownTable();
    if (!md) return;
    try {
      await navigator.clipboard.writeText(md);
      window.WPD?.toast?.("Comparison Markdown table copied");
    } catch {
      window.WPD?.toast?.("Could not copy Markdown");
    }
  });

  const dv = document.documentElement.dataset.v || "";
  fetch(`${base}assets/compare-index.json${dv ? `?v=${dv}` : ""}`)
    .then((r) => r.json())
    .then((list) => {
      items = Array.isArray(list) ? list : [];
      bySlug = new Map(items.map((it) => [it.slug, it]));

      const fragHtml = items
        .map((it) => `<option value="${esc(it.slug)}">[${esc(it.week)} · ${it.total.toFixed(1)}] ${esc(it.title.slice(0, 78))}</option>`)
        .join("");
      for (const sel of slots) {
        sel.insertAdjacentHTML("beforeend", fragHtml);
      }

      const params = new URLSearchParams(window.location.search);
      const urlIds = (params.get("ids") || "").split(",").map((s) => s.trim()).filter((s) => bySlug.has(s));
      const trayIds = (window.WPD?.getCompare?.() || []).map((x) => x.slug).filter((s) => bySlug.has(s));
      const defIds = (root.dataset.defaultIds || "").split(",").filter((s) => bySlug.has(s));
      const chosen = urlIds.length ? urlIds : (trayIds.length ? trayIds : defIds);
      selectedSlugs = [chosen[0] || "", chosen[1] || "", chosen[2] || ""];
      render();
    })
    .catch(() => {
      stage.innerHTML = `<div class="empty-block"><p>Could not load comparison dataset.</p></div>`;
    });
})();
