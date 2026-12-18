(() => {
  "use strict";

  // Without dialog support the original details and its links remain usable.
  function enhanceMenu(source) {
    if (!source || !window.HTMLDialogElement?.prototype.showModal) return;
    const summary = source.querySelector("summary");
    const opener = document.createElement("button");
    opener.type = "button";
    opener.className = summary.className;
    opener.append(...summary.childNodes);
    opener.setAttribute("aria-label", "メニューを開く");
    opener.setAttribute("aria-expanded", "false");
    opener.setAttribute("aria-haspopup", "dialog");
    const dialog = document.createElement("dialog");
    dialog.className = "drawer";
    dialog.id = "workspace-menu";
    dialog.setAttribute("aria-label", "メニュー");
    dialog.append(source.querySelector(".menu-panel"));
    opener.setAttribute("aria-controls", dialog.id);
    const close = dialog.querySelector(".menu-close");
    close.hidden = false;
    source.replaceWith(opener);
    document.body.append(dialog);
    opener.addEventListener("click", () => {
      dialog.showModal();
      opener.setAttribute("aria-expanded", "true");
      close.focus();
    });
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog || event.target.closest("a, .menu-close")) dialog.close();
    });
    dialog.addEventListener("close", () => {
      opener.setAttribute("aria-expanded", "false");
      if (document.activeElement === document.body) opener.focus({ preventScroll: true });
    });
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
