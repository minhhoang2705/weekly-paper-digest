// Progressive enhancement only: every page is fully readable without JavaScript.
(() => {
  const base = document.documentElement.dataset.base || "";

  // ---------------------------------------------------------------- toast helper
  const toastRegion = document.querySelector("[data-toast-region]");
  const showToast = (message) => {
    if (!toastRegion) return;
    const el = document.createElement("div");
    el.className = "toast";
    el.textContent = message;
    toastRegion.appendChild(el);
    window.setTimeout(() => el.remove(), 2800);
  };

  // ---------------------------------------------------------------- theme toggle
  const themeButtons = [...document.querySelectorAll("[data-theme-toggle]")];
  const syncThemeAria = (theme) => {
    for (const btn of themeButtons) {
      btn.setAttribute("aria-pressed", String(theme === "dark"));
    }
  };
  syncThemeAria(document.documentElement.getAttribute("data-theme") || "light");
  for (const btn of themeButtons) {
    btn.addEventListener("click", () => {
      const current = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
      const next = current === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", next);
      try { localStorage.setItem("wpd-theme", next); } catch {}
      syncThemeAria(next);
    });
  }

  // ---------------------------------------------------------------- mobile drawer
  const navToggle = document.querySelector("[data-nav-toggle]");
  const setNav = (open) => {
    document.body.classList.toggle("nav-open", open);
    navToggle?.setAttribute("aria-expanded", String(open));
    if (!open && navToggle && document.activeElement?.closest("#sidebar")) {
      navToggle.focus();
    }
  };
  navToggle?.addEventListener("click", () => setNav(!document.body.classList.contains("nav-open")));
  document.querySelector("[data-nav-close]")?.addEventListener("click", () => setNav(false));

  // ---------------------------------------------------------------- KaTeX math
  if (window.katex) {
    for (const el of document.querySelectorAll(".math.inline, .math.block")) {
      katex.render(el.textContent.trim(), el, {
        displayMode: el.classList.contains("block"),
        throwOnError: false,
      });
    }
  }

  // ---------------------------------------------------------------- Auto Analysis collapse + TOC
  const analysisToggle = document.querySelector("[data-analysis-toggle]");
  const analysis = document.getElementById("analysis-body");
  const tocLinks = [...document.querySelectorAll("[data-analysis-toc] .toc-link")];
  if (analysisToggle && analysis && analysis.querySelector(".is-secondary")) {
    const label = analysisToggle.querySelector("[data-toggle-label]");
    const setOpen = (open) => {
      analysis.classList.toggle("is-collapsed", !open);
      analysisToggle.setAttribute("aria-expanded", String(open));
      if (label) label.textContent = open ? "Key sections only" : "Full analysis";
      for (const link of tocLinks) {
        if (link.classList.contains("is-secondary-link")) {
          link.classList.toggle("is-collapsed-link", !open);
        }
      }
    };
    setOpen(false);
    analysisToggle.hidden = false;
    analysisToggle.addEventListener("click", () => setOpen(analysis.classList.contains("is-collapsed")));
    for (const link of tocLinks) {
      link.addEventListener("click", () => {
        if (link.classList.contains("is-secondary-link") && analysis.classList.contains("is-collapsed")) {
          setOpen(true);
        }
      });
    }
  }

  // ---------------------------------------------------------------- Copy link button
  const copyBtn = document.querySelector("[data-copy-link]");
  copyBtn?.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(window.location.href);
      const lbl = copyBtn.querySelector("[data-copy-label]");
      if (lbl) lbl.textContent = "Copied";
      showToast("Link copied to clipboard");
      window.setTimeout(() => { if (lbl) lbl.textContent = "Copy link"; }, 1800);
    } catch {
      showToast("Could not copy link");
    }
  });

  // ---------------------------------------------------------------- Research Feed filters + URL sync
  const form = document.querySelector("[data-feed-filters]");
  const list = document.querySelector("[data-feed-list]");
  if (form && list) {
    const rows = [...list.children];
    const count = document.querySelector("[data-feed-count]");
    const feedWrap = document.querySelector("[data-feed-wrap]");
    const emptyBox = document.querySelector("[data-feed-empty]");
    const emptyText = document.querySelector("[data-feed-empty-text]");
    const resetBtn = document.querySelector("[data-filter-reset]");
    const resetBtnEmpty = document.querySelector("[data-filter-reset-empty]");
    const clearSearchBtn = document.querySelector("[data-search-clear]");
    const topicChips = [...form.querySelectorAll("[data-topic-chip]")];

    const sorters = {
      week: null, // server order (newest week, then score)
      score: (a, b) => Number(b.dataset.score) - Number(a.dataset.score),
      date: (a, b) => (b.dataset.date || "").localeCompare(a.dataset.date || ""),
    };

    const syncChips = (topicVal) => {
      for (const chip of topicChips) {
        const active = chip.dataset.topicChip === topicVal;
        chip.classList.toggle("is-active", active);
        chip.setAttribute("aria-pressed", String(active));
      }
    };

    const readFromUrl = () => {
      const params = new URLSearchParams(window.location.search);
      if (params.has("q")) form.q.value = params.get("q") || "";
      if (params.has("topic")) form.topic.value = params.get("topic") || "";
      if (params.has("kind")) form.kind.value = params.get("kind") || "";
      if (params.has("sort") && sorters.hasOwnProperty(params.get("sort"))) {
        form.sort.value = params.get("sort");
      }
      form.top.checked = params.get("top") === "1";
      syncChips(form.topic.value);
    };

    const writeToUrl = () => {
      const params = new URLSearchParams();
      const q = form.q.value.trim();
      if (q) params.set("q", q);
      if (form.topic.value) params.set("topic", form.topic.value);
      if (form.kind.value) params.set("kind", form.kind.value);
      if (form.sort.value && form.sort.value !== "week") params.set("sort", form.sort.value);
      if (form.top.checked) params.set("top", "1");
      const query = params.toString();
      const next = query ? `${window.location.pathname}?${query}` : window.location.pathname;
      try { window.history.replaceState(null, "", next); } catch {}
    };

    const apply = (syncUrl = true) => {
      const q = form.q.value.trim().toLowerCase();
      const topic = form.topic.value;
      const kind = form.kind.value;
      const top = form.top.checked;
      const sort = form.sort.value;

      let shown = 0;
      for (const row of rows) {
        const visible = (!q || row.dataset.text.includes(q))
          && (!topic || row.dataset.topic === topic)
          && (!kind || row.dataset.kind === kind)
          && (!top || row.dataset.top === "yes");
        row.hidden = !visible;
        if (visible) shown += 1;
      }

      const sorter = sorters[sort];
      list.append(...(sorter ? [...rows].sort(sorter) : rows));

      const hasFilters = Boolean(q || topic || kind || top || sort !== "week");
      if (count) {
        count.textContent = hasFilters ? `${shown} of ${rows.length} items` : `${rows.length} items`;
      }
      if (resetBtn) resetBtn.hidden = !hasFilters;
      if (clearSearchBtn) clearSearchBtn.hidden = !form.q.value;
      if (feedWrap) feedWrap.hidden = shown === 0;
      if (emptyBox) emptyBox.hidden = shown > 0;
      if (emptyText && shown === 0) {
        emptyText.textContent = q
          ? `No items matched "${form.q.value.trim()}" with the current filters.`
          : "No items match this combination of filters.";
      }
      if (syncUrl) writeToUrl();
    };

    const resetAll = () => {
      form.q.value = "";
      form.topic.value = "";
      form.kind.value = "";
      form.sort.value = "week";
      form.top.checked = false;
      syncChips("");
      apply(true);
      form.q.focus();
    };

    let debounceTimer = null;
    form.q.addEventListener("input", () => {
      if (clearSearchBtn) clearSearchBtn.hidden = !form.q.value;
      window.clearTimeout(debounceTimer);
      debounceTimer = window.setTimeout(() => apply(true), 120);
    });
    form.addEventListener("change", () => apply(true));

    for (const chip of topicChips) {
      chip.addEventListener("click", () => {
        form.topic.value = chip.dataset.topicChip || "";
        syncChips(form.topic.value);
        apply(true);
      });
    }
    clearSearchBtn?.addEventListener("click", () => {
      form.q.value = "";
      apply(true);
      form.q.focus();
    });
    resetBtn?.addEventListener("click", resetAll);
    resetBtnEmpty?.addEventListener("click", resetAll);

    readFromUrl();
    apply(false);
  }

  // ---------------------------------------------------------------- Command Palette (Cmd/Ctrl+K)
  const dialog = document.getElementById("cmd-palette");
  const cmdInput = document.querySelector("[data-cmd-input]");
  const cmdResults = document.querySelector("[data-cmd-results]");
  const cmdOpeners = [...document.querySelectorAll("[data-cmd-open]")];
  const cmdClose = document.querySelector("[data-cmd-close]");

  const STATIC_PAGES = [
    { title: "Dashboard", sub: "Latest weekly top 10 & metrics", href: `${base}index.html` },
    { title: "Research Feed", sub: "Search and filter all analyzed papers", href: `${base}feed.html` },
    { title: "Weekly Digests", sub: "Archive of weekly ranked issues", href: `${base}digest.html` },
    { title: "Pipeline Configuration", sub: "Read-only config.yaml overview", href: `${base}settings.html` },
  ];

  let searchIndex = null;
  let searchLoading = null;
  let selectedIdx = 0;
  let lastTrigger = null;

  const ensureIndex = async () => {
    if (searchIndex !== null) return searchIndex;
    if (!searchLoading) {
      searchLoading = fetch(`${base}assets/search-index.json`)
        .then((r) => (r.ok ? r.json() : []))
        .catch(() => [])
        .then((data) => { searchIndex = Array.isArray(data) ? data : []; return searchIndex; });
    }
    return searchLoading;
  };

  const renderCmdResults = (query) => {
    if (!cmdResults) return;
    const q = query.trim().toLowerCase();
    const pages = STATIC_PAGES.filter((p) => !q || `${p.title} ${p.sub}`.toLowerCase().includes(q));
    const papers = (searchIndex || []).filter((item) => {
      if (!q) return Boolean(item.rank);
      const hay = `${item.title} ${item.topic} ${item.kind} ${item.week} ${item.authors}`.toLowerCase();
      return q.split(/\s+/).every((tok) => hay.includes(tok));
    }).slice(0, q ? 12 : 6);

    cmdResults.textContent = "";
    const links = [];

    const appendGroup = (heading, entries) => {
      if (!entries.length) return;
      const sec = document.createElement("div");
      sec.className = "cmd-section";
      sec.textContent = heading;
      cmdResults.appendChild(sec);
      for (const entry of entries) {
        const a = document.createElement("a");
        a.className = "cmd-item";
        a.setAttribute("role", "option");
        a.href = entry.href;
        const main = document.createElement("span");
        main.className = "cmd-item-main";
        const t = document.createElement("span");
        t.className = "cmd-item-title";
        t.textContent = entry.title;
        const s = document.createElement("span");
        s.className = "cmd-item-sub";
        s.textContent = entry.sub;
        main.append(t, s);
        a.appendChild(main);
        if (entry.badge) {
          const b = document.createElement("span");
          b.className = "cmd-item-score num";
          b.textContent = entry.badge;
          a.appendChild(b);
        }
        cmdResults.appendChild(a);
        links.push(a);
      }
    };

    appendGroup("Pages", pages);
    appendGroup(
      q ? "Matching items" : "Top ranked items",
      papers.map((p) => ({
        title: p.title,
        sub: `${p.topic || p.kind} · ${p.week}${p.authors ? ` · ${p.authors}` : ""}`,
        href: `${base}items/${p.slug}.html`,
        badge: `${Number(p.total).toFixed(1)}`,
      })),
    );

    if (!links.length) {
      const empty = document.createElement("div");
      empty.className = "cmd-empty";
      empty.textContent = `No pages or papers found for "${query.trim()}".`;
      cmdResults.appendChild(empty);
      selectedIdx = 0;
      return;
    }

    selectedIdx = 0;
    links[0].classList.add("is-selected");
  };

  const moveSelection = (delta) => {
    if (!cmdResults) return;
    const links = [...cmdResults.querySelectorAll(".cmd-item")];
    if (!links.length) return;
    links[selectedIdx]?.classList.remove("is-selected");
    selectedIdx = (selectedIdx + delta + links.length) % links.length;
    links[selectedIdx].classList.add("is-selected");
    links[selectedIdx].scrollIntoView({ block: "nearest" });
  };

  const openCmd = async (trigger) => {
    if (!dialog || typeof dialog.showModal !== "function") return;
    lastTrigger = trigger || document.activeElement;
    setNav(false);
    if (!dialog.open) dialog.showModal();
    if (cmdInput) {
      cmdInput.value = "";
      cmdInput.focus();
    }
    renderCmdResults("");
    await ensureIndex();
    if (dialog.open && cmdInput) renderCmdResults(cmdInput.value);
  };

  const closeCmd = () => {
    if (dialog?.open) dialog.close();
    if (lastTrigger instanceof HTMLElement) lastTrigger.focus();
  };

  for (const opener of cmdOpeners) {
    opener.addEventListener("click", () => openCmd(opener));
  }
  cmdClose?.addEventListener("click", closeCmd);
  dialog?.addEventListener("click", (e) => {
    if (e.target === dialog) closeCmd();
  });
  cmdInput?.addEventListener("input", () => renderCmdResults(cmdInput.value));
  cmdInput?.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") { e.preventDefault(); moveSelection(1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); moveSelection(-1); }
    else if (e.key === "Enter") {
      const active = cmdResults?.querySelector(".cmd-item.is-selected");
      if (active instanceof HTMLAnchorElement) {
        e.preventDefault();
        window.location.href = active.href;
      }
    }
  });

  // Global keyboard shortcuts
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      setNav(false);
      return;
    }
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if (dialog?.open) closeCmd();
      else openCmd(document.activeElement);
      return;
    }
    const target = e.target;
    const typing = target instanceof HTMLElement && (
      target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT" || target.isContentEditable
    );
    if (!typing && e.key === "/" && !e.metaKey && !e.ctrlKey && !e.altKey) {
      e.preventDefault();
      if (form?.q) {
        form.q.focus();
        form.q.select();
      } else {
        openCmd(document.activeElement);
      }
    }
  });
})();
