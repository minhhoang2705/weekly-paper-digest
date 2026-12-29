// Progressive enhancement only: every page is fully readable without JavaScript.
(() => {
  const base = document.documentElement.dataset.base || "";

  // Accent-insensitive Vietnamese/Latin folding for client-side search.
  const fold = (s) => (s || "")
    .toLowerCase()
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/đ/g, "d");

  // ---------------------------------------------------------------- toast
  const toastRegion = document.querySelector("[data-toast-region]");
  const showToast = (message) => {
    if (!toastRegion) return;
    const el = document.createElement("div");
    el.className = "toast";
    el.textContent = message;
    toastRegion.appendChild(el);
    window.setTimeout(() => el.remove(), 2600);
  };

  // ---------------------------------------------------------------- podcast chapters
  document.addEventListener("click", (event) => {
    const button = event.target instanceof Element ? event.target.closest("[data-seek]") : null;
    if (!button) return;
    const player = document.getElementById(button.dataset.player);
    if (!(player instanceof HTMLAudioElement)) return;
    const play = () => {
      player.currentTime = Number(button.dataset.seek);
      player.play().catch(() => {}); // the browser may refuse to play; the position is still set
    };
    if (player.readyState > 0) play();
    else {
      player.addEventListener("loadedmetadata", play, { once: true });
      player.load();
    }
  });

  // ---------------------------------------------------------------- theme toggle
  const themeButtons = [...document.querySelectorAll("[data-theme-toggle]")];
  const syncThemeAria = (theme) => {
    for (const btn of themeButtons) btn.setAttribute("aria-pressed", String(theme === "dark"));
  };
  syncThemeAria(document.documentElement.getAttribute("data-theme") || "light");
  for (const btn of themeButtons) {
    btn.addEventListener("click", () => {
      const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", next);
      try { localStorage.setItem("wpd-theme", next); } catch {}
      syncThemeAria(next);
    });
  }

  // ---------------------------------------------------------------- OS-aware shortcut hints
  const isMac = /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent || "");
  for (const el of document.querySelectorAll("[data-kbd-shortcut]")) {
    el.textContent = isMac ? "⌘K" : "Ctrl K";
  }
  for (const btn of document.querySelectorAll("[data-cmd-open]")) {
    btn.setAttribute("aria-label", isMac ? "Quick search (⌘K)" : "Quick search (Ctrl+K)");
  }
  for (const el of document.querySelectorAll("[data-footer-kbd]")) {
    el.textContent = isMac ? "PRESS / OR ⌘K TO SEARCH" : "PRESS / OR CTRL+K TO SEARCH";
  }

  // ---------------------------------------------------------------- mobile menu drawer
  const navToggle = document.querySelector("[data-nav-toggle]");
  const mobileNav = document.getElementById("mobile-nav");
  const setNav = (open) => {
    if (!mobileNav) return;
    mobileNav.hidden = !open;
    navToggle?.setAttribute("aria-expanded", String(open));
  };
  navToggle?.addEventListener("click", () => setNav(Boolean(mobileNav?.hidden)));

  // ---------------------------------------------------------------- KaTeX math
  if (window.katex) {
    for (const el of document.querySelectorAll(".math.inline, .math.block")) {
      katex.render(el.textContent.trim(), el, {
        displayMode: el.classList.contains("block"),
        throwOnError: false,
      });
    }
  }

  // ---------------------------------------------------------------- Reading Progress Bar
  const progressBar = document.querySelector("[data-reading-bar]");
  if (progressBar) {
    let raf = 0;
    const updateProgress = () => {
      raf = 0;
      const max = document.documentElement.scrollHeight - window.innerHeight;
      const ratio = max > 0 ? Math.min(1, Math.max(0, window.scrollY / max)) : 0;
      progressBar.style.transform = `scaleX(${ratio.toFixed(4)})`;
    };
    window.addEventListener("scroll", () => { if (!raf) raf = window.requestAnimationFrame(updateProgress); }, { passive: true });
    updateProgress();
  }

  // ---------------------------------------------------------------- Paper Analysis Collapse + TOC Scroll-Spy
  const analysis = document.getElementById("analysis-body");
  const togglePrimary = document.querySelector("[data-analysis-toggle]");
  const toggleMirror = document.querySelector("[data-analysis-toggle-mirror]");
  const tocLinks = [...document.querySelectorAll("[data-analysis-toc] .toc-item")];

  if (analysis && analysis.querySelector(".is-secondary")) {
    const labelA = togglePrimary?.querySelector("[data-toggle-label]");
    const labelB = toggleMirror?.querySelector("[data-toggle-label-mirror]");
    const setOpen = (open) => {
      analysis.classList.toggle("is-collapsed", !open);
      togglePrimary?.setAttribute("aria-expanded", String(open));
      toggleMirror?.setAttribute("aria-expanded", String(open));
      if (labelA) labelA.textContent = open ? "Core sections only" : "Show all sections";
      if (labelB) labelB.textContent = open ? "Core only" : "Full analysis";
      for (const link of tocLinks) {
        if (link.classList.contains("is-secondary-link")) {
          link.classList.toggle("is-collapsed-link", !open);
        }
      }
    };
    setOpen(true);
    if (togglePrimary) togglePrimary.hidden = false;
    if (toggleMirror) toggleMirror.hidden = false;
    const onToggle = () => setOpen(analysis.classList.contains("is-collapsed"));
    togglePrimary?.addEventListener("click", onToggle);
    toggleMirror?.addEventListener("click", onToggle);

    for (const link of tocLinks) {
      link.addEventListener("click", () => {
        if (link.classList.contains("is-secondary-link") && analysis.classList.contains("is-collapsed")) {
          setOpen(true);
        }
      });
    }
  }

  const summaryDetails = document.getElementById("sec-summary");
  if (summaryDetails && summaryDetails.tagName === "DETAILS") {
    for (const link of tocLinks) {
      if (link.dataset.tocSpy === "sec-summary") {
        link.addEventListener("click", () => { summaryDetails.open = true; });
      }
    }
  }

  if (tocLinks.length && "IntersectionObserver" in window) {
    const map = new Map();
    for (const link of tocLinks) {
      const id = link.dataset.tocSpy;
      const sec = id ? document.getElementById(id) : null;
      if (sec) map.set(sec, link);
    }
    const obs = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          for (const l of tocLinks) l.classList.remove("is-active");
          map.get(entry.target)?.classList.add("is-active");
        }
      }
    }, { rootMargin: "-90px 0px -65% 0px", threshold: 0 });
    for (const sec of map.keys()) obs.observe(sec);
  }

  // ---------------------------------------------------------------- Personal Reading State (Save / Read / Compare Dock)
  const readJson = (key, fallback) => {
    try {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch { return fallback; }
  };
  const writeJson = (key, val) => {
    try { localStorage.setItem(key, JSON.stringify(val)); } catch {}
  };

  let savedSet = new Set(readJson("wpd-saved", []));
  let readSet = new Set(readJson("wpd-read", []));
  let compareList = readJson("wpd-compare", []);
  if (!Array.isArray(compareList)) compareList = [];

  const dock = document.querySelector("[data-compare-dock]");
  const dockItems = document.querySelector("[data-compare-dock-items]");
  const dockGo = document.querySelector("[data-compare-go]");
  const dockClear = document.querySelector("[data-compare-clear]");

  let onReadingStateChange = () => {};

  const syncReadingUi = (scope = document) => {
    for (const btn of scope.querySelectorAll("[data-save-btn]")) {
      const on = savedSet.has(btn.dataset.saveBtn);
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-pressed", String(on));
      btn.textContent = on ? "Saved" : "Save";
    }
    for (const btn of scope.querySelectorAll("[data-read-btn]")) {
      const on = readSet.has(btn.dataset.readBtn);
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-pressed", String(on));
      btn.textContent = on ? "Read ✓" : "Mark read";
    }
    for (const btn of scope.querySelectorAll("[data-compare-btn]")) {
      const on = compareList.some((x) => x.slug === btn.dataset.compareBtn);
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-pressed", String(on));
      btn.textContent = on ? "In compare" : "+ Compare";
    }
    for (const card of scope.querySelectorAll(".cat-item[data-slug]")) {
      card.classList.toggle("is-read", readSet.has(card.dataset.slug));
      card.classList.toggle("is-saved", savedSet.has(card.dataset.slug));
    }
  };

  const renderCompareDock = () => {
    if (!dock || !dockItems || !dockGo) return;
    const onComparePage = Boolean(document.querySelector("[data-compare-root]"));
    if (!compareList.length || onComparePage) {
      dock.hidden = true;
      return;
    }
    dock.hidden = false;
    dockItems.textContent = "";
    for (const entry of compareList) {
      const pill = document.createElement("span");
      pill.className = "dock-pill";
      const lbl = document.createElement("span");
      lbl.className = "dock-pill-title";
      lbl.textContent = entry.title || entry.slug;
      const rm = document.createElement("button");
      rm.type = "button";
      rm.className = "dock-pill-rm";
      rm.setAttribute("aria-label", `Remove ${entry.title || entry.slug}`);
      rm.textContent = "×";
      rm.addEventListener("click", () => toggleCompare(entry.slug, entry.title));
      pill.append(lbl, rm);
      dockItems.appendChild(pill);
    }
    dockGo.href = `${base}compare.html?ids=${compareList.map((x) => encodeURIComponent(x.slug)).join(",")}`;
    dockGo.textContent = `Compare (${compareList.length}/3) →`;
  };

  const toggleSave = (slug) => {
    if (!slug) return;
    if (savedSet.has(slug)) { savedSet.delete(slug); showToast("Removed from saved list"); }
    else { savedSet.add(slug); showToast("Saved for later"); }
    writeJson("wpd-saved", [...savedSet]);
    syncReadingUi();
    onReadingStateChange();
  };

  const toggleRead = (slug, silent = false) => {
    if (!slug) return;
    if (readSet.has(slug)) { readSet.delete(slug); if (!silent) showToast("Marked unread"); }
    else { readSet.add(slug); if (!silent) showToast("Marked as read"); }
    writeJson("wpd-read", [...readSet]);
    syncReadingUi();
    onReadingStateChange();
  };

  const toggleCompare = (slug, title) => {
    if (!slug) return;
    const idx = compareList.findIndex((x) => x.slug === slug);
    if (idx >= 0) {
      compareList.splice(idx, 1);
    } else {
      if (compareList.length >= 3) {
        showToast("Compare tray holds up to 3 papers");
        return;
      }
      compareList.push({ slug, title: title || slug });
      showToast(`Added to compare (${compareList.length}/3)`);
    }
    writeJson("wpd-compare", compareList);
    syncReadingUi();
    renderCompareDock();
  };

  const bindDynamicButtons = (scope = document) => {
    for (const btn of scope.querySelectorAll("[data-save-btn]")) {
      if (btn.dataset.wpdBound) continue;
      btn.dataset.wpdBound = "1";
      btn.addEventListener("click", () => toggleSave(btn.dataset.saveBtn));
    }
    for (const btn of scope.querySelectorAll("[data-read-btn]")) {
      if (btn.dataset.wpdBound) continue;
      btn.dataset.wpdBound = "1";
      btn.addEventListener("click", () => toggleRead(btn.dataset.readBtn));
    }
    for (const btn of scope.querySelectorAll("[data-compare-btn]")) {
      if (btn.dataset.wpdBound) continue;
      btn.dataset.wpdBound = "1";
      btn.addEventListener("click", () => toggleCompare(btn.dataset.compareBtn, btn.dataset.compareTitle));
    }
    syncReadingUi(scope);
  };

  dockClear?.addEventListener("click", () => {
    compareList = [];
    writeJson("wpd-compare", compareList);
    syncReadingUi();
    renderCompareDock();
  });

  window.WPD = {
    toast: showToast,
    isSaved: (slug) => savedSet.has(slug),
    isRead: (slug) => readSet.has(slug),
    isCompared: (slug) => compareList.some((x) => x.slug === slug),
    getCompare: () => [...compareList],
    bindDynamicButtons,
  };

  bindDynamicButtons(document);
  renderCompareDock();

  // Paper utility bar: BibTeX, Markdown Brief, and automatic Read tracking after 60% scroll.
  const utilBar = document.querySelector("[data-paper-slug]");
  if (utilBar) {
    const paperSlug = utilBar.dataset.paperSlug;
    let exportData = {};
    const exportEl = utilBar.querySelector("[data-paper-export]");
    if (exportEl) {
      try { exportData = JSON.parse(exportEl.textContent || "{}"); } catch {}
    }
    utilBar.querySelector("[data-copy-bibtex]")?.addEventListener("click", async () => {
      if (!exportData.bibtex) return;
      try { await navigator.clipboard.writeText(exportData.bibtex); showToast("BibTeX citation copied"); }
      catch { showToast("Could not copy BibTeX"); }
    });
    utilBar.querySelector("[data-copy-brief]")?.addEventListener("click", async () => {
      if (!exportData.brief) return;
      try { await navigator.clipboard.writeText(exportData.brief); showToast("Markdown brief copied"); }
      catch { showToast("Could not copy brief"); }
    });
    if (paperSlug && !readSet.has(paperSlug)) {
      const markOnScroll = () => {
        const max = document.documentElement.scrollHeight - window.innerHeight;
        if (max > 200 && window.scrollY / max >= 0.58) {
          readSet.add(paperSlug);
          writeJson("wpd-read", [...readSet]);
          syncReadingUi();
          window.removeEventListener("scroll", markOnScroll);
        }
      };
      window.addEventListener("scroll", markOnScroll, { passive: true });
    }
  }

  // ---------------------------------------------------------------- Reader votes
  // A vote counts as sent only once it shows up in assets/votes.json, the votes this site was built
  // with: an issue that was opened but never submitted must not lose it.
  // id -> { v: 1 | -1 | 0 (withdrawn), blind, sent?: the line put into an issue, at?: which send that was }
  const VOTE_KEY = "wpd-votes";
  // Ids ever voted on where a score shows. Never cleared: such a vote stays not blind from then on.
  const SCORED_KEY = "wpd-votes-scored";
  const VOTE_SIGNS = { "1": "+", "-1": "-", "0": "~" };
  const BLIND_MARK = "*";
  const MAX_VOTES_PER_ISSUE = 100;
  const MAX_ISSUE_URL = 6000;          // GitHub answers 500 or 414 to URLs from about 7,000 characters
  const repoUrl = document.documentElement.dataset.repo || "";
  const voteDock = document.querySelector("[data-vote-dock]");
  const voteNote = document.querySelector("[data-vote-note]");
  const voteSend = document.querySelector("[data-vote-send]");
  const voteTabs = [...document.querySelectorAll("[data-vote-tab]")];
  const voteSets = [...document.querySelectorAll("[data-vote-set]")];
  const blindPage = voteSets.length > 0;   // only vote.html has vote sets, and it shows no score
  let localVotes = {};
  let receivedVotes = {};              // id -> [vote, blind 0 | 1], as the site was built
  let votesState = "loading";          // then "ok" or "failed"

  // Re-read before every change so a second tab cannot overwrite votes with its stale copy.
  const loadLocalVotes = () => {
    const stored = readJson(VOTE_KEY, localVotes);
    localVotes = stored && typeof stored === "object" && !Array.isArray(stored) ? stored : {};
  };
  const voteOf = (id) => localVotes[id]?.v ?? receivedVotes[id]?.[0] ?? 0;
  const voteLine = (id) => (localVotes[id].blind ? BLIND_MARK : "") + VOTE_SIGNS[localVotes[id].v];
  const opened = (id) => localVotes[id].sent === voteLine(id);
  const isReceived = (id) => {
    const { v, blind, sent } = localVotes[id];
    const got = receivedVotes[id];
    if (got === undefined) return v === 0 && sent === undefined;   // withdrawn before it ever left
    // The site may say "not blind" where this browser does not; the reverse is news it still needs.
    return got[0] === v && (blind || !got[1]) && (sent === undefined || opened(id));
  };
  const dropReceived = () => {
    if (votesState !== "ok") return;
    for (const id of Object.keys(localVotes)) {
      if (isReceived(id)) delete localVotes[id];
    }
  };

  const issueUrl = (ids) => {
    const body = ids.map((id) => `${voteLine(id)}${id}`).join("\n");
    return `${repoUrl}/issues/new?${new URLSearchParams({ title: "reader-votes", body })}`;
  };
  // While some vote is in no issue yet, a batch holds only such votes. After that a click is a resend,
  // and the votes opened longest ago go first, so repeated clicks reach every one of them.
  const nextBatch = () => {
    const ids = Object.keys(localVotes);
    const unsent = ids.filter((id) => !opened(id));
    const resend = unsent.length === 0;
    const pool = resend ? ids.sort((a, b) => localVotes[a].at - localVotes[b].at) : unsent;
    const chosen = [];
    for (const id of pool.slice(0, MAX_VOTES_PER_ISSUE)) {
      if (issueUrl([...chosen, id]).length > MAX_ISSUE_URL) break;
      chosen.push(id);
    }
    return { chosen, resend, waiting: resend ? 0 : unsent.length - chosen.length };
  };

  const syncVoteUi = () => {
    for (const btn of document.querySelectorAll("[data-vote-id]")) {
      const on = voteOf(btn.dataset.voteId) === Number(btn.dataset.voteValue);
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-pressed", String(on));
    }
    for (const set of voteSets) {
      const ids = [...set.querySelectorAll('[data-vote-value="1"]')].map((b) => b.dataset.voteId);
      const label = document.querySelector(`[data-vote-progress="${set.dataset.voteSet}"]`);
      if (label) label.textContent = `${ids.filter((id) => voteOf(id) !== 0).length}/${ids.length}`;
    }
    if (!voteDock || !voteSend || !voteNote) return;
    const { chosen, resend, waiting } = nextBatch();
    voteDock.hidden = votesState === "loading" || chosen.length === 0;
    if (voteDock.hidden) return;
    voteSend.textContent = `${resend ? "Gửi lại" : "Gửi"} ${chosen.length} bình chọn`;
    if (waiting) voteNote.textContent = `Còn ${waiting} phiếu cho lượt sau.`;
    else if (resend) voteNote.textContent = "Đã mở issue nhưng site chưa nhận. Đợi site cập nhật hoặc gửi lại.";
    else voteNote.textContent = "Mở một issue GitHub, nhớ bấm Submit.";
  };

  const toggleVote = (id, value) => {
    loadLocalVotes();
    const next = voteOf(id) === value ? 0 : value;
    const scored = readJson(SCORED_KEY, {}) || {};
    if (!blindPage) {
      scored[id] = 1;
      writeJson(SCORED_KEY, scored);
    }
    localVotes[id] = { ...localVotes[id], v: next, blind: blindPage && !scored[id] && receivedVotes[id]?.[1] !== 0 };
    dropReceived();
    writeJson(VOTE_KEY, localVotes);
    showToast(next === 0 ? "Vote withdrawn" : next === 1 ? "Voted up" : "Voted down");
    syncVoteUi();
  };

  for (const btn of document.querySelectorAll("[data-vote-id]")) {
    btn.addEventListener("click", () => toggleVote(btn.dataset.voteId, Number(btn.dataset.voteValue)));
  }
  voteSend?.addEventListener("click", () => {
    loadLocalVotes();
    const { chosen } = nextBatch();
    if (!chosen.length) return;
    const url = issueUrl(chosen);
    const at = 1 + Math.max(0, ...Object.values(localVotes).map((vote) => vote.at || 0));
    for (const id of chosen) Object.assign(localVotes[id], { sent: voteLine(id), at });
    writeJson(VOTE_KEY, localVotes);
    window.open(url, "_blank", "noopener");
    syncVoteUi();
  });
  window.addEventListener("storage", (event) => {
    if (event.key !== VOTE_KEY) return;
    loadLocalVotes();
    syncVoteUi();
  });

  const showVoteSet = (key) => {
    for (const set of voteSets) set.hidden = set.dataset.voteSet !== key;
    for (const tab of voteTabs) {
      const on = tab.dataset.voteTab === key;
      tab.classList.toggle("is-active", on);
      tab.setAttribute("aria-pressed", String(on));
    }
  };
  const chosenVoteTab = voteTabs.length ? readJson("wpd-vote-tab", null) : null;
  if (voteTabs.length) {
    showVoteSet(chosenVoteTab || "starter");
    for (const tab of voteTabs) {
      tab.addEventListener("click", () => {
        writeJson("wpd-vote-tab", tab.dataset.voteTab);
        showVoteSet(tab.dataset.voteTab);
      });
    }
  }

  loadLocalVotes();
  syncVoteUi();
  fetch(`${base}assets/votes.json`, { cache: "no-cache" })
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
    .then((data) => {
      receivedVotes = data;
      votesState = "ok";
      loadLocalVotes();
      dropReceived();
      writeJson(VOTE_KEY, localVotes);
    })
    .catch(() => { votesState = "failed"; })  // votes stay pending; sending one twice is harmless
    .finally(() => {
      syncVoteUi();
      // Once the starter set is done, the page opens on the weekly one.
      const starter = voteSets.find((set) => set.dataset.voteSet === "starter");
      if (starter && !chosenVoteTab) {
        const ids = [...starter.querySelectorAll("[data-vote-id]")].map((b) => b.dataset.voteId);
        if (ids.length && ids.every((id) => voteOf(id) !== 0)) showVoteSet("week");
      }
    });

  // ---------------------------------------------------------------- Copy Link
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

  // ---------------------------------------------------------------- Research Feed Interactive Catalog
  const form = document.querySelector("[data-feed-filters]");
  const list = document.querySelector("[data-feed-list]");
  if (form && list) {
    const PAGE_SIZE = 40;
    const rows = [...list.children];
    for (const row of rows) row._hay = fold(row.dataset.text || "");
    let visibleLimit = PAGE_SIZE;

    const count = document.querySelector("[data-feed-count]");
    const emptyBox = document.querySelector("[data-feed-empty]");
    const emptyText = document.querySelector("[data-feed-empty-text]");
    const resetBtn = document.querySelector("[data-filter-reset]");
    const resetBtnEmpty = document.querySelector("[data-filter-reset-empty]");
    const clearSearchBtn = document.querySelector("[data-search-clear]");
    const pager = document.querySelector("[data-feed-pager]");
    const pagerMeta = document.querySelector("[data-feed-pager-meta]");
    const loadMoreBtn = document.querySelector("[data-feed-more]");
    const showAllBtn = document.querySelector("[data-feed-all]");
    const topicChips = [...form.querySelectorAll("[data-topic-chip]")];
    const kindChips = [...form.querySelectorAll("[data-kind-chip]")];
    const sortChips = [...form.querySelectorAll("[data-sort-chip]")];
    const stateChips = [...form.querySelectorAll("[data-state-chip]")];
    const viewButtons = [...document.querySelectorAll("[data-view-btn]")];
    const syncBtn = document.querySelector("[data-reading-sync]");
    const importInput = document.querySelector("[data-reading-import]");

    const sorters = {
      week: null,
      score: (a, b) => Number(b.dataset.score) - Number(a.dataset.score),
      date: (a, b) => (b.dataset.date || "").localeCompare(a.dataset.date || ""),
    };

    // The fit chip is only rendered once the model has enough votes.
    if (sortChips.some((chip) => chip.dataset.sortChip === "fit")) {
      sorters.fit = (a, b) => Number(b.dataset.fit) - Number(a.dataset.fit);
    }

    const syncGroup = (nodes, attr, val) => {
      for (const el of nodes) {
        const on = el.dataset[attr] === val;
        el.classList.toggle("is-active", on);
        el.setAttribute("aria-pressed", String(on));
      }
    };

    const setView = (view, syncUrl = true) => {
      const normalized = view === "list" ? "list" : "grid";
      list.dataset.view = normalized;
      syncGroup(viewButtons, "viewBtn", normalized);
      try { localStorage.setItem("wpd-feed-view", normalized); } catch {}
      if (syncUrl) writeToUrl();
    };

    const readFromUrl = () => {
      const params = new URLSearchParams(window.location.search);
      if (params.has("q")) form.q.value = params.get("q") || "";
      if (params.has("topic")) {
        const rawT = params.get("topic") || "";
        const aliasHit = topicChips.find((c) => c.dataset.topicChip === rawT || c.dataset.topicLabel === rawT);
        form.topic.value = aliasHit ? (aliasHit.dataset.topicChip || "") : rawT;
      }
      if (params.has("kind")) form.kind.value = params.get("kind") || "";
      if (params.has("week")) form.week.value = params.get("week") || "";
      if (form.tag && params.has("tag")) form.tag.value = params.get("tag") || "";
      if (form.state && params.has("state")) form.state.value = params.get("state") || "";
      if (params.has("sort") && Object.prototype.hasOwnProperty.call(sorters, params.get("sort"))) {
        form.sort.value = params.get("sort");
      }
      form.top.checked = params.get("top") === "1";
      if (form.code) form.code.checked = params.get("code") === "1";

      syncGroup(topicChips, "topicChip", form.topic.value);
      syncGroup(kindChips, "kindChip", form.kind.value);
      syncGroup(sortChips, "sortChip", form.sort.value);
      if (form.state) syncGroup(stateChips, "stateChip", form.state.value);

      let savedView = "grid";
      try { savedView = localStorage.getItem("wpd-feed-view") || "grid"; } catch {}
      setView(params.get("view") || savedView, false);
    };

    const writeToUrl = () => {
      const params = new URLSearchParams();
      const q = form.q.value.trim();
      if (q) params.set("q", q);
      if (form.topic.value) params.set("topic", form.topic.value);
      if (form.kind.value) params.set("kind", form.kind.value);
      if (form.week.value) params.set("week", form.week.value);
      if (form.tag?.value) params.set("tag", form.tag.value);
      if (form.state?.value) params.set("state", form.state.value);
      if (form.sort.value && form.sort.value !== "week") params.set("sort", form.sort.value);
      if (form.top.checked) params.set("top", "1");
      if (form.code?.checked) params.set("code", "1");
      if (list.dataset.view === "list") params.set("view", "list");
      const query = params.toString();
      const next = query ? `${window.location.pathname}?${query}` : window.location.pathname;
      try { window.history.replaceState(null, "", next); } catch {}
    };

    const apply = (syncUrl = true, resetPage = true) => {
      if (resetPage) visibleLimit = PAGE_SIZE;
      const rawQ = form.q.value.trim();
      const tokens = fold(rawQ).split(/\s+/).filter(Boolean);
      const topic = form.topic.value;
      const kind = form.kind.value;
      const week = form.week.value;
      const tag = form.tag?.value || "";
      const readState = form.state?.value || "";
      const top = form.top.checked;
      const code = Boolean(form.code?.checked);
      const sort = form.sort.value;

      const sorter = sorters[sort];
      const ordered = sorter ? [...rows].sort(sorter) : rows;

      let matched = 0;
      let displayed = 0;
      for (const row of ordered) {
        const rowTags = row.dataset.tags ? row.dataset.tags.split("|") : [];
        const slug = row.dataset.slug || "";
        const ok = (!tokens.length || tokens.every((tok) => row._hay.includes(tok)))
          && (!topic || row.dataset.topic === topic)
          && (!kind || row.dataset.kind === kind)
          && (!week || row.dataset.week === week)
          && (!tag || rowTags.includes(tag))
          && (!top || row.dataset.top === "yes")
          && (!code || row.dataset.code === "yes")
          && (!readState || (readState === "saved" ? savedSet.has(slug) : !readSet.has(slug)));
        if (ok) {
          matched += 1;
          const showNow = matched <= visibleLimit;
          row.hidden = !showNow;
          if (showNow) displayed += 1;
        } else {
          row.hidden = true;
        }
      }

      list.append(...ordered);

      const hasFilters = Boolean(rawQ || topic || kind || week || tag || readState || top || code || sort !== "week");
      if (count) count.textContent = hasFilters ? `${matched} of ${rows.length} items` : `${rows.length} items`;
      if (resetBtn) resetBtn.hidden = !hasFilters;
      if (clearSearchBtn) clearSearchBtn.hidden = !form.q.value;
      list.hidden = matched === 0;
      if (emptyBox) emptyBox.hidden = matched > 0;
      if (emptyText && matched === 0) {
        emptyText.textContent = rawQ
          ? `No items matched "${rawQ}" with the active filters.`
          : "No items match this combination of filters.";
      }
      if (pager) {
        const remaining = matched - displayed;
        pager.hidden = remaining <= 0;
        if (pagerMeta) pagerMeta.textContent = `Showing ${displayed} of ${matched} items`;
        if (loadMoreBtn) loadMoreBtn.textContent = `Load ${Math.min(PAGE_SIZE, remaining)} more`;
      }
      if (syncUrl) writeToUrl();
    };

    const resetAll = () => {
      form.q.value = "";
      form.topic.value = "";
      form.kind.value = "";
      form.week.value = "";
      if (form.tag) form.tag.value = "";
      if (form.state) form.state.value = "";
      form.sort.value = "week";
      form.top.checked = false;
      if (form.code) form.code.checked = false;
      syncGroup(topicChips, "topicChip", "");
      syncGroup(kindChips, "kindChip", "");
      syncGroup(sortChips, "sortChip", "week");
      if (form.state) syncGroup(stateChips, "stateChip", "");
      apply(true);
      form.q.focus();
    };

    let timer = null;
    form.q.addEventListener("input", () => {
      if (clearSearchBtn) clearSearchBtn.hidden = !form.q.value;
      window.clearTimeout(timer);
      timer = window.setTimeout(() => apply(true), 120);
    });
    form.addEventListener("change", () => apply(true));

    for (const chip of topicChips) {
      chip.addEventListener("click", () => {
        form.topic.value = chip.dataset.topicChip || "";
        syncGroup(topicChips, "topicChip", form.topic.value);
        apply(true);
      });
    }
    for (const chip of kindChips) {
      chip.addEventListener("click", () => {
        form.kind.value = chip.dataset.kindChip || "";
        syncGroup(kindChips, "kindChip", form.kind.value);
        apply(true);
      });
    }
    for (const chip of sortChips) {
      chip.addEventListener("click", () => {
        form.sort.value = chip.dataset.sortChip || "week";
        syncGroup(sortChips, "sortChip", form.sort.value);
        apply(true);
      });
    }
    for (const chip of stateChips) {
      chip.addEventListener("click", () => {
        if (!form.state) return;
        form.state.value = chip.dataset.stateChip || "";
        syncGroup(stateChips, "stateChip", form.state.value);
        apply(true);
      });
    }
    for (const btn of list.querySelectorAll("[data-quick-tag]")) {
      btn.addEventListener("click", () => {
        if (!form.tag) return;
        form.tag.value = btn.dataset.quickTag || "";
        apply(true);
        window.scrollTo({ top: 0, behavior: "smooth" });
      });
    }
    syncBtn?.addEventListener("click", () => {
      if (savedSet.size === 0 && readSet.size === 0 && importInput) {
        importInput.click();
        return;
      }
      const payload = JSON.stringify({ saved: [...savedSet], read: [...readSet] }, null, 2);
      const blob = new Blob([payload], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "research-monitor-reading-list.json";
      a.click();
      URL.revokeObjectURL(url);
      showToast(`Exported ${savedSet.size} saved & ${readSet.size} read (Shift+click to import)`);
    });
    syncBtn?.addEventListener("click", (e) => {
      if (e.shiftKey && importInput) { e.preventDefault(); importInput.click(); }
    }, true);
    importInput?.addEventListener("change", async () => {
      const f = importInput.files?.[0];
      if (!f) return;
      try {
        const parsed = JSON.parse(await f.text());
        for (const s of parsed.saved || []) savedSet.add(s);
        for (const r of parsed.read || []) readSet.add(r);
        writeJson("wpd-saved", [...savedSet]);
        writeJson("wpd-read", [...readSet]);
        syncReadingUi();
        apply(false, false);
        showToast(`Imported reading list (${savedSet.size} saved, ${readSet.size} read)`);
      } catch {
        showToast("Invalid reading list JSON");
      }
      importInput.value = "";
    });
    onReadingStateChange = () => {
      if (form.state?.value) apply(false, false);
    };
    for (const btn of viewButtons) {
      btn.addEventListener("click", () => setView(btn.dataset.viewBtn || "grid", true));
    }
    clearSearchBtn?.addEventListener("click", () => {
      form.q.value = "";
      apply(true);
      form.q.focus();
    });
    resetBtn?.addEventListener("click", resetAll);
    resetBtnEmpty?.addEventListener("click", resetAll);
    loadMoreBtn?.addEventListener("click", () => {
      visibleLimit += PAGE_SIZE;
      apply(false, false);
    });
    showAllBtn?.addEventListener("click", () => {
      visibleLimit = rows.length;
      apply(false, false);
    });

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
    { title: "This Week", sub: "Current issue cover story and top 10", href: `${base}index.html` },
    { title: "Research Feed", sub: "Filter and explore every analyzed item", href: `${base}feed.html` },
    { title: "Speech AI Trends", sub: "Weekly volume, rising methods, benchmarks, and authors", href: `${base}trends.html` },
    { title: "Research Graph", sub: "Interactive citation, shared-ref, and similarity topology", href: `${base}graph.html` },
    { title: "Compare Papers", sub: "Side-by-side 5-axis radar overlay and rubric comparison", href: `${base}compare.html` },
    { title: "Blind Voting", sub: "Vote without seeing scores, to teach the preference model", href: `${base}vote.html` },
    { title: "Weekly Issues", sub: "Back-issue archive with Markdown exports", href: `${base}digest.html` },
    { title: "Methodology & Pipeline", sub: "Scoring weights, topics, and sources", href: `${base}settings.html` },
  ];

  let searchIndex = null;
  let searchLoading = null;
  let selectedIdx = 0;
  let lastTrigger = null;

  const ensureIndex = async () => {
    if (searchIndex !== null) return searchIndex;
    if (!searchLoading) {
      const dv = document.documentElement.dataset.v || "";
      searchLoading = fetch(`${base}assets/search-index.json${dv ? `?v=${dv}` : ""}`)
        .then((r) => (r.ok ? r.json() : []))
        .catch(() => [])
        .then((data) => { searchIndex = Array.isArray(data) ? data : []; return searchIndex; });
    }
    return searchLoading;
  };

  const renderCmdResults = (query) => {
    if (!cmdResults) return;
    const q = fold(query.trim());
    const tokens = q ? q.split(/\s+/).filter(Boolean) : [];
    const pages = STATIC_PAGES.filter((p) => !tokens.length || tokens.every((tok) => fold(`${p.title} ${p.sub}`).includes(tok)));
    const papers = (searchIndex || []).filter((item) => {
      if (!tokens.length) return Boolean(item.rank);
      if (item._hay === undefined) {
        item._hay = fold(`${item.title} ${item.topic} ${item.topic_key || ""} ${item.kind} ${item.week} ${item.authors} ${item.search || ""}`);
      }
      return tokens.every((tok) => item._hay.includes(tok));
    }).slice(0, tokens.length ? 12 : 6);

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
      q ? "Matching papers" : "Top ranked papers",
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
    if (cmdInput) { cmdInput.value = ""; cmdInput.focus(); }
    renderCmdResults("");
    await ensureIndex();
    if (dialog.open && cmdInput) renderCmdResults(cmdInput.value);
  };

  const closeCmd = () => {
    if (dialog?.open) dialog.close();
    if (lastTrigger instanceof HTMLElement) lastTrigger.focus();
  };

  for (const opener of cmdOpeners) opener.addEventListener("click", () => openCmd(opener));
  cmdClose?.addEventListener("click", closeCmd);
  dialog?.addEventListener("click", (e) => { if (e.target === dialog) closeCmd(); });
  cmdInput?.addEventListener("input", () => renderCmdResults(cmdInput.value));
  cmdInput?.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.preventDefault(); closeCmd(); return; }
    if (e.key === "ArrowDown") { e.preventDefault(); moveSelection(1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); moveSelection(-1); }
    else if (e.key === "Enter") {
      const active = cmdResults?.querySelector(".cmd-item.is-selected");
      if (active instanceof HTMLAnchorElement) { e.preventDefault(); window.location.href = active.href; }
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { setNav(false); return; }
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
      if (form?.q) { form.q.focus(); form.q.select(); }
      else openCmd(document.activeElement);
    }
  });
})();
