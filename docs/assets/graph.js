// Interactive Canvas Research Graph: Cluster Map, Timeline Lineage (W40..W50), and Ego-Graph.
(() => {
  const stage = document.querySelector("[data-graph-stage]");
  const canvas = document.querySelector("[data-graph-canvas]");
  const tooltip = document.querySelector("[data-graph-tooltip]");
  const statusEl = document.querySelector("[data-graph-status]");
  const inspector = document.querySelector("[data-graph-inspector]");
  if (!stage || !canvas || !inspector) return;

  const base = document.documentElement.dataset.base || "";
  const ctx = canvas.getContext("2d");
  const modeBtns = [...document.querySelectorAll("[data-graph-mode]")];
  const searchInput = document.querySelector("[data-graph-search]");
  const topicSelect = document.querySelector("[data-graph-topic]");
  const edgeKindSelect = document.querySelector("[data-graph-edge-kind]");
  const topOnlyCb = document.querySelector("[data-graph-top]");
  const codeOnlyCb = document.querySelector("[data-graph-code]");
  const zoomBtns = [...document.querySelectorAll("[data-graph-zoom]")];

  const fold = (s) => (s || "").toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/đ/g, "d");
  const esc = (s) => String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  let data = null;
  let byId = new Map();
  let bySlug = new Map();
  let adj = new Map(); // id -> [{other, edge}]

  let mode = "cluster"; // cluster | timeline | ego
  let selectedId = null;
  let hoveredId = null;
  let zoom = 1;
  let panX = 0;
  let panY = 0;
  let dragging = false;
  let dragMoved = false;
  let dragStart = { x: 0, y: 0, panX: 0, panY: 0 };

  let visibleIds = new Set();
  let visibleEdges = [];
  let posMap = new Map(); // id -> {x, y} in logical canvas coords
  let stageW = 760;
  let stageH = 580;

  const topicDisplay = (topic) => (data?.meta?.topic_labels && data.meta.topic_labels[topic]) || topic || "";

  const topicColor = (topic) => {
    const cs = getComputedStyle(document.documentElement);
    const key = `--topic-${(topic || "other").toLowerCase().replace(/\s+/g, "-")}`;
    return cs.getPropertyValue(key).trim() || cs.getPropertyValue("--topic-other").trim() || "#666";
  };

  const themeColors = () => {
    const cs = getComputedStyle(document.documentElement);
    return {
      bg: cs.getPropertyValue("--surface").trim() || "#fff",
      sunken: cs.getPropertyValue("--surface-sunken").trim() || "#f4f3ef",
      text: cs.getPropertyValue("--text").trim() || "#111",
      muted: cs.getPropertyValue("--text-muted").trim() || "#666",
      rule: cs.getPropertyValue("--rule").trim() || "#ddd",
      ruleMid: cs.getPropertyValue("--rule-mid").trim() || "#bbb",
      accent: cs.getPropertyValue("--accent").trim() || "#c83714",
      pro: cs.getPropertyValue("--pro").trim() || "#2e7d32",
    };
  };

  const nodeRadius = (nd) => {
    const baseR = 4.2 + Math.max(0, (nd.total - 45) / 55) * 6.5;
    if (nd.id === selectedId) return baseR + 2.6;
    if (nd.rank) return baseR + 1.2;
    return baseR;
  };

  const resize = () => {
    const rect = stage.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    stageW = Math.max(300, Math.round(rect.width));
    stageH = Math.max(420, Math.round(rect.height));
    canvas.width = Math.round(stageW * dpr);
    canvas.height = Math.round(stageH * dpr);
    canvas.style.width = `${stageW}px`;
    canvas.style.height = `${stageH}px`;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    computePositions();
    draw();
  };

  const syncModeButtons = () => {
    for (const b of modeBtns) {
      const on = b.dataset.graphMode === mode;
      b.classList.toggle("is-active", on);
      b.setAttribute("aria-pressed", String(on));
    }
  };

  const computeFilterAndPositions = () => {
    if (!data) return;
    const topicVal = topicSelect?.value || "";
    const edgeVal = edgeKindSelect?.value || "all";
    const topOnly = Boolean(topOnlyCb?.checked);
    const codeOnly = Boolean(codeOnlyCb?.checked);
    const qTokens = fold(searchInput?.value.trim() || "").split(/\s+/).filter(Boolean);

    const baseAllowed = new Set();
    for (const nd of data.nodes) {
      if (topicVal && nd.topic !== topicVal) continue;
      if (topOnly && !nd.rank) continue;
      if (codeOnly && !nd.has_code) continue;
      if (qTokens.length) {
        const hay = fold(`${nd.title} ${nd.topic} ${topicDisplay(nd.topic)} ${nd.week} ${(nd.tech || []).join(" ")} ${(nd.bench || []).join(" ")}`);
        if (!qTokens.every((t) => hay.includes(t))) continue;
      }
      baseAllowed.add(nd.id);
    }

    const edgeAllowed = (e) => {
      if (edgeVal === "citation") return e.kind === "citation";
      if (edgeVal === "refs") return e.kind === "citation" || e.kind === "bib_coupling";
      return true;
    };

    if (mode === "ego") {
      if (!selectedId || !byId.has(selectedId)) {
        const best = [...data.nodes].sort((a, b) => b.total - a.total)[0];
        selectedId = best?.id || null;
      }
      visibleIds = new Set();
      if (selectedId) {
        visibleIds.add(selectedId);
        const hop1 = new Set();
        for (const item of adj.get(selectedId) || []) {
          if (!edgeAllowed(item.edge)) continue;
          hop1.add(item.other);
          visibleIds.add(item.other);
        }
        // Add strongest 2nd-hop bridges (capped so Ego-Graph stays crisp & readable).
        const hop2Scores = new Map();
        for (const h1 of hop1) {
          for (const item of adj.get(h1) || []) {
            if (!edgeAllowed(item.edge)) continue;
            if (visibleIds.has(item.other)) continue;
            const prev = hop2Scores.get(item.other) || 0;
            if (item.edge.weight > prev) hop2Scores.set(item.other, item.edge.weight);
          }
        }
        [...hop2Scores.entries()]
          .sort((a, b) => b[1] - a[1])
          .slice(0, 18)
          .forEach(([nid]) => visibleIds.add(nid));
      }
      visibleEdges = data.edges.filter(
        (e) => edgeAllowed(e) && visibleIds.has(e.source) && visibleIds.has(e.target),
      );
    } else {
      visibleIds = baseAllowed;
      visibleEdges = data.edges.filter(
        (e) => edgeAllowed(e) && visibleIds.has(e.source) && visibleIds.has(e.target),
      );
      if (edgeVal === "citation") {
        // Keep only nodes participating in citations so direct citation chains stand out cleanly.
        const citedNodes = new Set();
        for (const e of visibleEdges) { citedNodes.add(e.source); citedNodes.add(e.target); }
        visibleIds = citedNodes;
      }
    }

    computePositions();
    if (statusEl) {
      const citeN = visibleEdges.filter((e) => e.kind === "citation").length;
      statusEl.textContent = `${visibleIds.size} nodes · ${visibleEdges.length} edges` + (citeN ? ` (${citeN} citations)` : "");
    }
    draw();
  };

  const computePositions = () => {
    posMap.clear();
    if (!data) return;
    const w = stageW;
    const h = stageH;
    const padX = 56;
    const padY = 48;

    if (mode === "cluster") {
      const scale = Math.min(w - padX * 2, h - padY * 2) * 0.48;
      const cx = w / 2;
      const cy = h / 2;
      for (const nd of data.nodes) {
        posMap.set(nd.id, { x: cx + nd.x * scale, y: cy + nd.y * scale });
      }
      return;
    }

    if (mode === "timeline") {
      const weeks = data.meta.weeks || [];
      const topics = data.meta.topics || [];
      const weekIdx = new Map(weeks.map((wk, i) => [wk, i]));
      const topicIdx = new Map(topics.map((t, i) => [t, i]));
      const laneH = (h - padY * 2) / Math.max(1, topics.length);
      const colW = (w - padX * 2) / Math.max(1, weeks.length - 1);

      // Spread nodes cleanly inside each (week, topic) cell by score.
      const buckets = new Map();
      for (const nd of data.nodes) {
        if (!visibleIds.has(nd.id)) continue;
        const key = `${nd.week}|${nd.topic}`;
        if (!buckets.has(key)) buckets.set(key, []);
        buckets.get(key).push(nd);
      }
      for (const list of buckets.values()) {
        list.sort((a, b) => b.total - a.total);
        const cnt = list.length;
        list.forEach((nd, k) => {
          const wi = weekIdx.get(nd.week) || 0;
          const ti = topicIdx.get(nd.topic) || 0;
          const baseX = padX + wi * colW;
          const baseY = padY + (ti + 0.5) * laneH;
          const jitterX = cnt > 1 ? (((k % 3) - 1) * Math.min(12, colW * 0.16)) : 0;
          const jitterY = cnt > 1 ? (((k / Math.max(1, cnt - 1)) - 0.5) * Math.min(laneH * 0.68, cnt * 8)) : 0;
          posMap.set(nd.id, { x: baseX + jitterX, y: baseY + jitterY });
        });
      }
      return;
    }

    if (mode === "ego" && selectedId) {
      const cx = w / 2;
      const cy = h / 2;
      posMap.set(selectedId, { x: cx, y: cy });
      const hop1 = [];
      const hop1Set = new Set();
      for (const item of adj.get(selectedId) || []) {
        if (visibleIds.has(item.other) && !hop1Set.has(item.other)) {
          hop1Set.add(item.other);
          hop1.push(item);
        }
      }
      hop1.sort((a, b) => b.edge.weight - a.edge.weight);
      const r1 = Math.min(w, h) * 0.25;
      hop1.forEach((item, i) => {
        const ang = (2 * Math.PI * i) / Math.max(1, hop1.length) - Math.PI / 2;
        posMap.set(item.other, { x: cx + r1 * Math.cos(ang), y: cy + r1 * Math.sin(ang) });
      });
      const hop2 = [...visibleIds].filter((id) => id !== selectedId && !hop1Set.has(id));
      const r2 = Math.min(w, h) * 0.42;
      hop2.forEach((id, i) => {
        const ang = (2 * Math.PI * i) / Math.max(1, hop2.length) - Math.PI / 2 + 0.2;
        posMap.set(id, { x: cx + r2 * Math.cos(ang), y: cy + r2 * Math.sin(ang) });
      });
    }
  };

  const toScreen = (p) => ({ x: p.x * zoom + panX, y: p.y * zoom + panY });
  const toWorld = (sx, sy) => ({ x: (sx - panX) / zoom, y: (sy - panY) / zoom });

  const draw = () => {
    if (!data) return;
    const w = stageW;
    const h = stageH;
    const pal = themeColors();
    ctx.save();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.restore();
    ctx.fillStyle = pal.sunken;
    ctx.fillRect(0, 0, w, h);

    // Background guide grid for Timeline mode.
    if (mode === "timeline") {
      const weeks = data.meta.weeks || [];
      const topics = data.meta.topics || [];
      const padX = 56;
      const padY = 48;
      const laneH = (h - padY * 2) / Math.max(1, topics.length);
      const colW = (w - padX * 2) / Math.max(1, weeks.length - 1);

      ctx.save();
      ctx.font = '600 10px "JetBrains Mono", monospace';
      topics.forEach((t, ti) => {
        const yTop = padY + ti * laneH;
        const sy = toScreen({ x: 0, y: yTop }).y;
        ctx.strokeStyle = pal.rule;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(0, sy);
        ctx.lineTo(w, sy);
        ctx.stroke();
        ctx.fillStyle = topicColor(t);
        ctx.fillText(topicDisplay(t).toUpperCase(), 12, sy + 15);
      });
      weeks.forEach((wk, wi) => {
        const sx = toScreen({ x: padX + wi * colW, y: 0 }).x;
        ctx.strokeStyle = pal.rule;
        ctx.lineWidth = 0.6;
        ctx.beginPath();
        ctx.moveTo(sx, 22);
        ctx.lineTo(sx, h - 22);
        ctx.stroke();
        ctx.fillStyle = pal.muted;
        ctx.textAlign = "center";
        ctx.fillText(wk.split("-").pop(), sx, h - 10);
      });
      ctx.restore();
    }

    const focusId = hoveredId || selectedId;
    const focusNeighbors = new Set();
    if (focusId) {
      focusNeighbors.add(focusId);
      for (const e of visibleEdges) {
        if (e.source === focusId) focusNeighbors.add(e.target);
        if (e.target === focusId) focusNeighbors.add(e.source);
      }
    }

    // Draw edges.
    for (const e of visibleEdges) {
      const pa = posMap.get(e.source);
      const pb = posMap.get(e.target);
      if (!pa || !pb) continue;
      const sa = toScreen(pa);
      const sb = toScreen(pb);
      const active = !focusId || e.source === focusId || e.target === focusId;

      ctx.save();
      if (e.kind === "citation") {
        ctx.strokeStyle = pal.accent;
        ctx.lineWidth = active ? 2.0 : 0.8;
        ctx.globalAlpha = active ? 0.92 : 0.14;
      } else if (e.kind === "bib_coupling") {
        ctx.strokeStyle = pal.text;
        ctx.lineWidth = active ? 1.35 : 0.7;
        ctx.globalAlpha = active ? 0.42 : 0.08;
      } else {
        ctx.strokeStyle = pal.muted;
        ctx.lineWidth = active ? 1.1 : 0.6;
        ctx.setLineDash([4, 3]);
        ctx.globalAlpha = active ? 0.48 : 0.08;
      }

      ctx.beginPath();
      if (mode === "timeline") {
        const mx = (sa.x + sb.x) / 2;
        const my = (sa.y + sb.y) / 2 - Math.min(48, Math.abs(sa.x - sb.x) * 0.18 + 14);
        ctx.moveTo(sa.x, sa.y);
        ctx.quadraticCurveTo(mx, my, sb.x, sb.y);
      } else {
        ctx.moveTo(sa.x, sa.y);
        ctx.lineTo(sb.x, sb.y);
      }
      ctx.stroke();

      // Arrowhead for direct citations when highlighted.
      if (e.kind === "citation" && active) {
        const ang = Math.atan2(sb.y - sa.y, sb.x - sa.x);
        const rT = nodeRadius(byId.get(e.target)) + 3;
        const tx = sb.x - Math.cos(ang) * rT;
        const ty = sb.y - Math.sin(ang) * rT;
        ctx.fillStyle = pal.accent;
        ctx.beginPath();
        ctx.moveTo(tx, ty);
        ctx.lineTo(tx - 7 * Math.cos(ang - 0.4), ty - 7 * Math.sin(ang - 0.4));
        ctx.lineTo(tx - 7 * Math.cos(ang + 0.4), ty - 7 * Math.sin(ang + 0.4));
        ctx.closePath();
        ctx.fill();
      }
      ctx.restore();
    }

    // Draw nodes.
    const labelsToDraw = [];
    for (const id of visibleIds) {
      const nd = byId.get(id);
      const p = posMap.get(id);
      if (!nd || !p) continue;
      const s = toScreen(p);
      const r = nodeRadius(nd);
      const isDim = Boolean(focusId && !focusNeighbors.has(id));
      const isSelected = id === selectedId;
      const isHovered = id === hoveredId;

      ctx.save();
      ctx.globalAlpha = isDim ? 0.16 : 0.96;
      ctx.fillStyle = topicColor(nd.topic);
      ctx.beginPath();
      ctx.arc(s.x, s.y, r, 0, Math.PI * 2);
      ctx.fill();

      // Ring for selected / top-ranked / code nodes.
      if (isSelected || isHovered) {
        ctx.lineWidth = 2.4;
        ctx.strokeStyle = pal.text;
        ctx.stroke();
      } else if (nd.rank && !isDim) {
        ctx.lineWidth = 1.4;
        ctx.strokeStyle = pal.bg;
        ctx.stroke();
      }
      ctx.restore();

      const shouldLabel =
        isSelected ||
        isHovered ||
        (mode === "ego" && !isDim) ||
        (focusId && focusNeighbors.has(id) && focusNeighbors.size <= 14) ||
        (!focusId && nd.total >= 80 && zoom >= 0.9);
      if (shouldLabel) {
        labelsToDraw.push({ nd, s, r, isSelected, isHovered });
      }
    }

    // Draw crisp foreground labels with right-edge flip and bounding-box collision avoidance.
    labelsToDraw.sort((a, b) => (b.isSelected ? 2 : b.isHovered ? 1 : 0) - (a.isSelected ? 2 : a.isHovered ? 1 : 0) || b.nd.total - a.nd.total);
    const placedBoxes = [];
    const overlaps = (box) => placedBoxes.some((p) => !(box.x2 < p.x1 || box.x1 > p.x2 || box.y2 < p.y1 || box.y1 > p.y2));

    ctx.save();
    for (const { nd, s, r, isSelected, isHovered } of labelsToDraw) {
      const short = nd.title.length > 34 ? `${nd.title.slice(0, 33)}…` : nd.title;
      ctx.font = isSelected || isHovered ? '600 11.5px "Be Vietnam Pro", sans-serif' : '500 10.5px "Be Vietnam Pro", sans-serif';
      const tw = ctx.measureText(short).width;
      const pad = 3;
      const boxH = 16;
      const preferLeft = s.x + r + 6 + tw + pad > w - 8;
      const lx = preferLeft ? Math.max(8, s.x - r - 6 - tw) : s.x + r + 5;
      const ly = Math.max(16, Math.min(h - 8, s.y + 4));
      const box = { x1: lx - pad, y1: ly - 12, x2: lx + tw + pad, y2: ly - 12 + boxH };
      if (!isSelected && !isHovered && overlaps(box)) continue;
      placedBoxes.push(box);
      ctx.fillStyle = pal.bg;
      ctx.globalAlpha = 0.9;
      ctx.fillRect(box.x1, box.y1, box.x2 - box.x1, boxH);
      ctx.globalAlpha = 1;
      ctx.fillStyle = isSelected ? pal.accent : pal.text;
      ctx.fillText(short, lx, ly);
    }
    ctx.restore();
  };

  const hitTest = (sx, sy) => {
    let best = null;
    let bestDist = Infinity;
    for (const id of visibleIds) {
      const nd = byId.get(id);
      const p = posMap.get(id);
      if (!nd || !p) continue;
      const s = toScreen(p);
      const d = Math.hypot(sx - s.x, sy - s.y);
      const hitR = nodeRadius(nd) + 5;
      if (d <= hitR && d < bestDist) {
        best = nd;
        bestDist = d;
      }
    }
    return best;
  };

  const renderInspector = () => {
    if (!selectedId || !byId.has(selectedId)) {
      inspector.innerHTML = `<div class="inspector-empty"><span class="dossier-kicker">INSPECTOR</span><p class="muted">Click any node to inspect its summary, tags, and connected papers. Double-click a node to center its 1-hop Ego-Graph.</p></div>`;
      return;
    }
    const nd = byId.get(selectedId);
    const neighbors = (adj.get(selectedId) || [])
      .map((item) => ({ node: byId.get(item.other), edge: item.edge }))
      .filter((x) => x.node)
      .sort((a, b) => (a.edge.kind === "citation" ? -1 : 0) - (b.edge.kind === "citation" ? -1 : 0) || b.edge.weight - a.edge.weight)
      .slice(0, 12);

    const tagsHtml = [...(nd.tech || []), ...(nd.bench || [])]
      .map((t) => `<a class="mini-tag" href="${base}feed.html?tag=${encodeURIComponent(t)}">${esc(t)}</a>`)
      .join("");

    const neighborsHtml = neighbors.length
      ? neighbors
          .map(({ node: nb, edge }) => {
            const reasons = (edge.reasons || [])
              .map((r) => `<span class="reason-pill${r === "Cites" || r === "Cited by" ? " is-cite" : r.includes("shared refs") ? " is-ref" : ""}">${esc(r)}</span>`)
              .join("");
            return `<button class="inspector-neighbor" type="button" data-jump-node="${esc(nb.id)}">
              <span class="inspector-nb-top"><span class="mono-tag num">${esc(nb.week)}</span><span class="num">${nb.total.toFixed(1)}</span></span>
              <span class="inspector-nb-title">${esc(nb.title)}</span>
              <span class="inspector-nb-reasons">${reasons}</span>
            </button>`;
          })
          .join("")
      : `<p class="muted">No strong connections above threshold.</p>`;

    const saved = window.WPD?.isSaved?.(nd.slug) ? "true" : "false";
    const compared = window.WPD?.isCompared?.(nd.slug) ? "true" : "false";

    inspector.innerHTML = `
      <div class="inspector-card">
        <div class="inspector-head">
          <span class="mono-tag num">${esc(nd.week)}</span>
          ${nd.rank ? `<span class="rank-inline num">TOP ${esc(nd.rank)}</span>` : ""}
          <span class="topic-label topic-fg-${esc(nd.topic.toLowerCase().replace(/\s+/g, "-"))}">${esc(topicDisplay(nd.topic))}</span>
          ${nd.has_code ? `<span class="code-tag">CODE</span>` : ""}
        </div>
        <h2 class="inspector-title"><a href="${base}items/${esc(nd.slug)}.html">${esc(nd.title)}</a></h2>
        <div class="inspector-score-line">
          <span class="inspector-score num">${nd.total.toFixed(1)}</span><span class="muted num">/100</span>
          ${nd.refs ? `<span class="mono-tag num">${nd.refs} refs</span>` : ""}
          ${nd.cited_by ? `<span class="mono-tag num">${nd.cited_by} cites</span>` : ""}
        </div>
        ${nd.tldr ? `<p class="inspector-tldr">${esc(nd.tldr)}</p>` : ""}
        ${tagsHtml ? `<div class="inspector-tags">${tagsHtml}</div>` : ""}
        <div class="inspector-actions">
          <a class="btn btn-accent btn-sm" href="${base}items/${esc(nd.slug)}.html">Full analysis →</a>
          <button class="btn btn-outline btn-sm" type="button" data-enter-ego>Ego-Graph</button>
          <button class="chip-act${compared === "true" ? " is-active" : ""}" type="button" data-compare-btn="${esc(nd.slug)}" data-compare-title="${esc(nd.title)}" aria-pressed="${compared}">${compared === "true" ? "In compare" : "+ Compare"}</button>
          <button class="chip-act${saved === "true" ? " is-active" : ""}" type="button" data-save-btn="${esc(nd.slug)}" aria-pressed="${saved}">${saved === "true" ? "Saved" : "Save"}</button>
        </div>
        <div class="inspector-neighbors">
          <span class="telemetry-subheading">CONNECTED (${neighbors.length})</span>
          ${neighborsHtml}
        </div>
      </div>`;

    inspector.querySelector("[data-enter-ego]")?.addEventListener("click", () => {
      mode = "ego";
      zoom = 1; panX = 0; panY = 0;
      syncModeButtons();
      computeFilterAndPositions();
    });
    for (const btn of inspector.querySelectorAll("[data-jump-node]")) {
      btn.addEventListener("click", () => {
        selectedId = btn.dataset.jumpNode;
        if (mode === "ego") computeFilterAndPositions();
        else draw();
        renderInspector();
      });
    }
    window.WPD?.bindDynamicButtons?.(inspector);
  };

  // Pointer interactions.
  canvas.addEventListener("mousedown", (e) => {
    dragging = true;
    dragMoved = false;
    dragStart = { x: e.clientX, y: e.clientY, panX, panY };
  });
  window.addEventListener("mousemove", (e) => {
    const rect = canvas.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;
    if (dragging) {
      const dx = e.clientX - dragStart.x;
      const dy = e.clientY - dragStart.y;
      if (Math.hypot(dx, dy) > 3) dragMoved = true;
      panX = dragStart.panX + dx;
      panY = dragStart.panY + dy;
      draw();
      return;
    }
    if (sx < 0 || sy < 0 || sx > rect.width || sy > rect.height) {
      if (hoveredId) { hoveredId = null; draw(); }
      if (tooltip) tooltip.hidden = true;
      return;
    }
    const hit = hitTest(sx, sy);
    const nextHover = hit ? hit.id : null;
    if (nextHover !== hoveredId) {
      hoveredId = nextHover;
      canvas.style.cursor = hit ? "pointer" : "grab";
      draw();
    }
    if (tooltip) {
      if (hit) {
        tooltip.hidden = false;
        tooltip.innerHTML = `<strong>${esc(hit.title)}</strong><span>${esc(topicDisplay(hit.topic))} · ${esc(hit.week)} · ${hit.total.toFixed(1)}/100</span>`;
        tooltip.style.left = `${Math.min(rect.width - 240, sx + 14)}px`;
        tooltip.style.top = `${Math.max(8, sy - 14)}px`;
      } else {
        tooltip.hidden = true;
      }
    }
  });
  window.addEventListener("mouseup", (e) => {
    if (!dragging) return;
    dragging = false;
    if (!dragMoved) {
      const rect = canvas.getBoundingClientRect();
      const hit = hitTest(e.clientX - rect.left, e.clientY - rect.top);
      if (hit) {
        selectedId = hit.id;
        if (mode === "ego") computeFilterAndPositions();
        else draw();
        renderInspector();
      }
    }
  });
  canvas.addEventListener("dblclick", (e) => {
    const rect = canvas.getBoundingClientRect();
    const hit = hitTest(e.clientX - rect.left, e.clientY - rect.top);
    if (hit) {
      selectedId = hit.id;
      mode = "ego";
      zoom = 1; panX = 0; panY = 0;
      syncModeButtons();
      computeFilterAndPositions();
      renderInspector();
    }
  });
  canvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;
    const before = toWorld(sx, sy);
    const factor = e.deltaY < 0 ? 1.15 : 0.87;
    zoom = Math.max(0.45, Math.min(4.5, zoom * factor));
    panX = sx - before.x * zoom;
    panY = sy - before.y * zoom;
    draw();
  }, { passive: false });

  for (const btn of modeBtns) {
    btn.addEventListener("click", () => {
      mode = btn.dataset.graphMode || "cluster";
      zoom = 1; panX = 0; panY = 0;
      syncModeButtons();
      computeFilterAndPositions();
      renderInspector();
    });
  }
  for (const btn of zoomBtns) {
    btn.addEventListener("click", () => {
      const act = btn.dataset.graphZoom;
      const w = stageW;
      const h = stageH;
      if (act === "reset") { zoom = 1; panX = 0; panY = 0; }
      else {
        const before = toWorld(w / 2, h / 2);
        zoom = Math.max(0.45, Math.min(4.5, zoom * (act === "in" ? 1.25 : 0.8)));
        panX = w / 2 - before.x * zoom;
        panY = h / 2 - before.y * zoom;
      }
      draw();
    });
  }
  searchInput?.addEventListener("input", () => {
    computeFilterAndPositions();
    if (visibleIds.size === 1) {
      selectedId = [...visibleIds][0];
      renderInspector();
    }
  });
  topicSelect?.addEventListener("change", computeFilterAndPositions);
  edgeKindSelect?.addEventListener("change", computeFilterAndPositions);
  topOnlyCb?.addEventListener("change", computeFilterAndPositions);
  codeOnlyCb?.addEventListener("change", computeFilterAndPositions);

  // Redraw when Dark/Light theme toggles.
  new MutationObserver(() => draw()).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  window.addEventListener("resize", resize);

  // Bootstrap.
  const dv = document.documentElement.dataset.v || "";
  fetch(`${base}assets/graph.json${dv ? `?v=${dv}` : ""}`)
    .then((r) => r.json())
    .then((payload) => {
      data = payload;
      byId = new Map(data.nodes.map((nd) => [nd.id, nd]));
      bySlug = new Map(data.nodes.map((nd) => [nd.slug, nd]));
      adj = new Map(data.nodes.map((nd) => [nd.id, []]));
      for (const e of data.edges) {
        adj.get(e.source)?.push({ other: e.target, edge: e });
        adj.get(e.target)?.push({ other: e.source, edge: e });
      }
      const params = new URLSearchParams(window.location.search);
      const focusSlug = params.get("focus");
      if (focusSlug && bySlug.has(focusSlug)) {
        selectedId = bySlug.get(focusSlug).id;
        mode = "ego";
      } else {
        const topNode = [...data.nodes].sort((a, b) => b.total - a.total)[0];
        selectedId = topNode?.id || null;
      }
      syncModeButtons();
      resize();
      computeFilterAndPositions();
      renderInspector();
    })
    .catch(() => {
      if (statusEl) statusEl.textContent = "Failed to load graph.json";
    });
})();
