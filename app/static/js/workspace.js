(() => {
  "use strict";

  // 絞り込みの対象は、この人のメニューにある画面名と検索語だけ。
  function setupJump(panel, openNavigation) {
    const box = panel.querySelector(".jump-search");
    if (!box) return () => {};
    const input = box.querySelector("input");
    const output = box.querySelector("output");
    const groups = [...panel.querySelectorAll("nav")];
    const normalize = text => text.normalize("NFKC").toLowerCase().trim();
    const pages = [...panel.querySelectorAll("nav a")].map(link => ({
      link, title: normalize(link.textContent), words: normalize(link.dataset.terms || "")
    }));
    const index = window.Fuse && new Fuse(pages, {
      keys: ["title", "words"], threshold: .28, ignoreLocation: true
    });
    let first;
    function update() {
      const query = normalize(input.value);
      const matches = query && index ? index.search(query).map(hit => hit.item) : [];
      const exact = pages.filter(page => page.title.includes(query) || page.words.includes(query));
      const results = exact.length ? exact : matches;
      first = query ? results[0]?.link : null;
      for (const page of pages) {
        page.link.hidden = !results.includes(page);
        page.link.toggleAttribute("data-best", page.link === first);
      }
      for (const group of groups) {
        group.hidden = !group.querySelector("a:not([hidden])");
        for (const heading of group.querySelectorAll("strong")) heading.hidden = Boolean(query);
      }
      output.textContent = !query ? "" : first
        ? results.length + "件　Enter で「" + first.textContent.trim() + "」へ"
        : "該当する画面がありません。別の言葉をお試しください。";
    }
    function reset() { input.value = ""; update(); }
    input.addEventListener("input", update);
    input.addEventListener("keydown", event => {
      if (event.isComposing) return;
      if (event.key === "Escape" && input.value) {
        event.preventDefault();
        reset();
      } else if (event.key === "Enter" && first) {
        event.preventDefault();
        first.click();
      } else if (event.key === "ArrowDown" && first) {
        event.preventDefault();
        first.focus();
      }
    });
    if (/Mac|iPhone|iPad/.test(navigator.platform)) box.querySelector("kbd").textContent = "⌘ K";
    document.addEventListener("keydown", event => {
      if (event.isComposing || event.altKey || event.shiftKey || event.defaultPrevented ||
          !(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "k") return;
      if (document.querySelector("dialog[open]:not(.drawer)")) return;
      event.preventDefault();
      openNavigation();
      input.focus();
      input.select();
    });
    box.hidden = false;
    return reset;
  }

  // 広い画面とドロワーで同じリンクを使い、画面幅が変わっても二重に表示しない。
  function enhanceMenu(source) {
    if (!source || !window.HTMLDialogElement?.prototype.showModal) return;
    const summary = source.querySelector("summary");
    const opener = document.createElement("button");
    opener.type = "button";
    opener.className = summary.className;
    opener.append(...summary.childNodes);
    source.replaceWith(opener);
    const panel = source.querySelector(".menu-panel");
    const close = panel.querySelector(".menu-close");
    const shell = opener.closest(".shell");
    const rail = document.getElementById("work-nav");
    const wide = window.matchMedia("(min-width: 1120px)");
    const desktop = () => rail && wide.matches;
    const dialog = document.createElement("dialog");
    dialog.className = "drawer";
    dialog.id = "workspace-menu";
    dialog.setAttribute("aria-label", "メニュー");
    document.body.append(dialog);
    let collapsed = false;
    try { collapsed = sessionStorage.getItem("compact-menu") === "yes"; } catch { /* 保存なしでも使える */ }

    function layout() {
      const pinned = Boolean(desktop() && !collapsed);
      if (dialog.open && desktop()) dialog.close();
      if (rail) rail.hidden = !pinned;
      shell.toggleAttribute("data-sidebar", pinned);
      close.hidden = Boolean(desktop());
      const parent = desktop() ? rail : dialog;
      if (parent !== panel.parentElement) parent.append(panel);
      if (desktop()) opener.removeAttribute("aria-haspopup");
      else opener.setAttribute("aria-haspopup", "dialog");
      const expanded = pinned || dialog.open;
      opener.setAttribute("aria-label", expanded ? "メニューを閉じる" : "メニューを開く");
      opener.setAttribute("aria-expanded", String(expanded));
      opener.setAttribute("aria-controls", parent.id);
    }
    function toggle() {
      if (desktop()) {
        collapsed = !collapsed;
        try { sessionStorage.setItem("compact-menu", collapsed ? "yes" : "no"); } catch { /* この画面だけに反映 */ }
      } else if (!dialog.open) {
        dialog.showModal();
        close.focus();
      }
      layout();
    }
    const reset = setupJump(panel, () => {
      if (desktop() ? collapsed : !dialog.open) toggle();
    });
    opener.addEventListener("click", toggle);
    dialog.addEventListener("click", event => {
      if (event.target === dialog || event.target.closest(".menu-close")) dialog.close();
    });
    panel.addEventListener("click", event => {
      if (!event.target.closest("a")) return;
      if (dialog.open) dialog.close();
      reset();
    });
    dialog.addEventListener("close", () => {
      reset();
      layout();
      if (document.activeElement === document.body) opener.focus({ preventScroll: true });
    });
    function highlight() {
      const links = [...panel.querySelectorAll("nav a")].filter(link => link.pathname === location.pathname);
      const active = links.find(link => link.hash && link.hash === location.hash) || links.find(link => !link.hash);
      for (const link of links) {
        if (link === active) link.setAttribute("aria-current", link.hash ? "location" : "page");
        else link.removeAttribute("aria-current");
      }
    }
    wide.addEventListener("change", () => { reset(); layout(); });
    window.addEventListener("hashchange", highlight);
    window.addEventListener("pageshow", () => { reset(); layout(); highlight(); });
    layout();
    highlight();
  }

  function enableSearch(section) {
    const filters = section.querySelector(".filters");
    if (!filters || !window.Fuse) return;
    const search = filters.querySelector("input");
    const choices = [...filters.querySelectorAll("select")];
    const rows = [...section.querySelectorAll("tr[data-status]")];
    const normalize = (value) => value.normalize("NFKC").trim().toLowerCase();
    const names = rows.map(row => normalize(row.querySelector("[data-search]").textContent));
    const index = new Fuse(names, { threshold: 0.22, ignoreLocation: true });
    function update() {
      const query = normalize(search.value);
      const hits = query ? new Set(index.search(query).map(result => result.refIndex)) : null;
      let count = 0;
      rows.forEach((row, i) => {
        const match = !hits || hits.has(i) || names[i].includes(query);
        row.hidden = !match || choices.some(choice => choice.value &&
          row.dataset[choice.dataset.field] !== choice.value);
        if (!row.hidden) count++;
        else row.querySelectorAll("details[open]").forEach(detail => { detail.open = false; });
      });
      filters.querySelector("output").textContent = count
        ? count + " / " + rows.length + " 件" : "該当する項目がありません。条件を変えてください。";
    }
    function setFilters(status = "", role = "") {
      search.value = "";
      choices.forEach(choice => { choice.value = choice.dataset.field === "status" ? status : role; });
      update();
    }
    document.querySelectorAll("[data-preset] a").forEach(link => {
      if (link.hash !== "#" + section.id) return;
      link.addEventListener("click", () => {
        const preset = link.closest("[data-preset]").dataset;
        setFilters(preset.preset, preset.presetRole);
      });
    });
    filters.addEventListener("input", update);
    filters.querySelector("button").addEventListener("click", () => {
      setFilters();
      search.focus();
    });
    filters.hidden = false;
    update();
  }

  const role = document.querySelector("#invitation select[name=role]");
  if (role) {
    const showRelevantFields = () => {
      document.querySelectorAll("[data-for-role]").forEach(group => {
        group.hidden = group.dataset.forRole !== role.value;
      });
    };
    role.addEventListener("change", showRelevantFields);
    showRelevantFields();
  }

  enhanceMenu(document.querySelector(".menu-source"));
  document.querySelectorAll("[data-list]").forEach(enableSearch);
})();
