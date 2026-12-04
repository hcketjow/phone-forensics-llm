"use strict";

const state = { cases: [], caseId: null, case: null, tab: "phones", phoneSub: {}, conv: {}, poll: null,
  tables: {}, convOpts: {} };
const findElement = (selector, root = document) => root.querySelector(selector);
const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[character]));
const ICON_PATHS = {
  send: '<path d="M8 13V3M3.5 7.5 8 3l4.5 4.5"/>', calendar: '<rect x="2.5" y="3.5" width="11" height="10" rx="2"/><path d="M2.5 7h11M5.5 2v3M10.5 2v3"/>',
  trash: '<path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.6 8.5h5.8l.6-8.5"/>', copy: '<rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/><path d="M10.5 5.5v-3h-8v8h3"/>',
  folder: '<path d="M2 4.8c0-.8.6-1.3 1.3-1.3h2.9l1.5 1.7h5c.7 0 1.3.6 1.3 1.3v5c0 .7-.6 1.3-1.3 1.3H3.3c-.7 0-1.3-.6-1.3-1.3V4.8Z"/>',
  edit: '<path d="M3 13l.6-2.8 7.2-7.2 2.2 2.2-7.2 7.2L3 13Z"/>', more: '<circle cx="3.5" cy="8" r=".8"/><circle cx="8" cy="8" r=".8"/><circle cx="12.5" cy="8" r=".8"/>',
};
const icon = (name) => `<svg class="icon" viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON_PATHS[name]}</svg>`;
const formatTime = (time) => (time ? escapeHtml(time.slice(0, 16)) : '<span class="hint">bez czasu</span>');
const statusClass = (status) => ({ "gotowe": "ok", "przetwarzanie": "busy", "w kolejce": "busy", "oczekuje": "busy", "błąd": "bad", "przerwane": "bad", "dodany": "new" }[status] || "");
const STATUS_LABELS = { "dodany": "czeka na uruchomienie", "w kolejce": "w kolejce", "przetwarzanie": "przetwarzanie", "gotowe": "gotowe",
  "błąd": "błąd", "przerwane": "przerwane" };
const busy = (phone) => ["przetwarzanie", "w kolejce", "oczekuje"].includes(phone.status);

async function api(path, options = {}) {
  const requestOptions = { ...options };
  if (requestOptions.json !== undefined) {
    requestOptions.body = JSON.stringify(requestOptions.json);
    requestOptions.headers = { "Content-Type": "application/json", ...(requestOptions.headers || {}) };
    delete requestOptions.json;
  }
  const response = await fetch(path, requestOptions);
  const data = response.headers.get("Content-Type")?.includes("json") ? await response.json() : await response.text();
  if (!response.ok) throw new Error(data?.error || data || response.statusText);
  return data;
}

function toast(message, isError = false) {
  const element = document.createElement("div");
  element.textContent = message;
  Object.assign(element.style, {
    position: "fixed", right: "18px", bottom: "18px", padding: "10px 14px", borderRadius: "10px", zIndex: 99,
    background: isError ? "var(--danger)" : "var(--accent)", color: "#fff", maxWidth: "420px", boxShadow: "0 4px 14px rgba(0,0,0,.2)",
  });
  document.body.appendChild(element);
  setTimeout(() => element.remove(), isError ? 7000 : 3500);
}

function modal({ title, html = "", confirm = "OK", cancel = "Anuluj", danger = false, requireText = null, focusField = false }) {
  return new Promise((resolve) => {
    const dialog = findElement("#modal");
    dialog.innerHTML = `<form method="dialog" class="modal-form">
        <h3>${escapeHtml(title)}</h3><div class="modal-body">${html}</div>
        ${requireText ? `<label class="confirm-label">Aby potwierdzić, wpisz: <b>${escapeHtml(requireText)}</b><input class="confirm-text" autocomplete="off"></label>` : ""}
        <div class="line modal-actions">
          <button value="ok" class="ok ${danger ? "danger-solid" : "primary"}" ${requireText ? "disabled" : ""}>${escapeHtml(confirm)}</button>
          ${cancel === null ? "" : `<button value="cancel" class="ghost cancel-btn" formnovalidate>${escapeHtml(cancel)}</button>`}
        </div></form>`;
    const confirmButton = findElement(".ok", dialog), typed = findElement(".confirm-text", dialog);
    if (typed) typed.oninput = () => { confirmButton.disabled = typed.value.trim() !== requireText.trim(); };
    dialog.returnValue = "";
    dialog.onclose = () => {
      if (dialog.returnValue !== "ok") return resolve(null);
      const values = {};
      dialog.querySelectorAll("[name]").forEach((field) => { values[field.name] = field.value; });
      resolve(values);
    };
    dialog.showModal();
    const first = focusField ? dialog.querySelector("[name]") : null;
    (first || typed || dialog.querySelector(".cancel-btn") || confirmButton).focus();
  });
}

function setupMenu(button) {
  const list = button.nextElementSibling;
  button.onclick = (event) => {
    event.stopPropagation();
    document.querySelectorAll(".menu-list").forEach((menu) => { if (menu !== list) menu.hidden = true; });
    list.hidden = !list.hidden;
  };
  list.onclick = () => { list.hidden = true; };
}
document.addEventListener("click", () => document.querySelectorAll(".menu-list").forEach((menu) => { menu.hidden = true; }));

let uploading = 0;
window.addEventListener("beforeunload", (event) => { if (uploading) { event.preventDefault(); event.returnValue = ""; } });

const fileUrl = (phoneId, path) => `/api/phones/${phoneId}/file?path=${encodeURIComponent(path)}`;

const phonesLabel = (number) => `${number} ${number === 1 ? "telefon" : number % 10 >= 2 && number % 10 <= 4 && !(number % 100 >= 12 && number % 100 <= 14) ? "telefony" : "telefonów"}`;
const caseDate = (value) => {
  const date = new Date(`${(value || "").slice(0, 10)}T12:00:00`);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString("pl-PL", { day: "numeric", month: "short", year: "numeric" });
};
const SEARCH_FROM = 6;

async function loadCases() {
  state.cases = await api("/api/cases");
  findElement("#case-count").textContent = state.cases.length || "";
  findElement("#case-search").hidden = state.cases.length < SEARCH_FROM;
  drawCases();
}

function drawCases() {
  const list = findElement("#case-list"), search = findElement("#case-search");
  const words = search.hidden ? [] : search.value.toLowerCase().split(/\s+/).filter(Boolean);
  const visible = state.cases.filter((caseItem) => words.every((word) => caseItem.name.toLowerCase().includes(word)));
  list.innerHTML = visible.length ? "" : `<p class="hint small px-2">${state.cases.length ? "Brak pasujących spraw." : "Nie ma jeszcze żadnej sprawy."}</p>`;
  for (const caseItem of visible) {
    const button = document.createElement("button"), active = caseItem.id === state.caseId;
    button.type = "button";
    button.className = `case-item ${active ? "active" : ""}`;
    if (active) button.setAttribute("aria-current", "true");
    button.title = caseItem.name;
    button.innerHTML = `<span class="case-mark">${icon("folder")}</span><span class="case-text"><b>${escapeHtml(caseItem.name)}</b><small>${phonesLabel(caseItem.phones)} · ${escapeHtml(caseDate(caseItem.created_at))}</small></span>`;
    button.onclick = () => openCase(caseItem.id);
    list.appendChild(button);
  }
}

findElement("#case-search").oninput = drawCases;

async function openCase(caseId, tab = "phones") {
  state.caseId = caseId;
  state.tab = tab;
  localStorage.setItem("caseId", caseId);
  await refreshCase();
  await loadCases();
}

async function refreshCase(renderTab = true) {
  if (!state.caseId) return;
  try {
    state.case = await api(`/api/cases/${state.caseId}`);
  } catch (error) {
    state.caseId = null; state.case = null;
    findElement("#case").hidden = true; findElement("#welcome").hidden = false;
    return;
  }
  findElement("#welcome").hidden = true;
  findElement("#case").hidden = false;
  findElement("#case-title").textContent = state.case.name;
  findElement("#case-desc-view").textContent = state.case.description || "Brak opisu – kliknij „Edytuj sprawę”, aby go dodać.";
  findElement("#case-desc-view").classList.toggle("hint", !state.case.description);
  renderTabs();
  if (renderTab) renderTabContent();
  schedulePoll();
}

function schedulePoll() {
  clearTimeout(state.poll);
  if (state.case?.phones.some(busy)) {
    state.poll = setTimeout(async () => {
      const before = JSON.stringify(state.case.phones.map((phone) => [phone.id, phone.status, phone.stage, phone.progress]));
      await refreshCase(false);
      const after = JSON.stringify(state.case.phones.map((phone) => [phone.id, phone.status, phone.stage, phone.progress]));
      if (before !== after || state.tab === "phones" || String(state.tab).startsWith("phone-")) renderTabContent(true);
    }, 3000);
  }
}

function renderTabs() {
  const tabs = findElement("#tabs");
  tabs.innerHTML = "";
  const add = (key, label, html) => {
    const button = document.createElement("button");
    button.className = state.tab === key ? "active" : "";
    button.innerHTML = html || escapeHtml(label);
    button.onclick = () => { state.tab = key; renderTabs(); renderTabContent(); };
    tabs.appendChild(button);
  };
  add("phones", "Telefony");
  for (const phone of state.case.phones) {
    add(`phone-${phone.id}`, phone.name, `<span class="dot ${statusClass(phone.status)}"></span>${escapeHtml(phone.name)}`);
  }
  add("links", "Powiązania");
  add("chat", "Rozmowa z Bielikiem", chatBusy(state.caseId)
    ? '<span class="dot busy pulse"></span>Rozmowa z Bielikiem · odpowiada…' : null);
  if (!["phones", "links", "chat"].includes(state.tab) && !state.case.phones.some((phone) => `phone-${phone.id}` === state.tab)) {
    state.tab = "phones";
  }
}

function renderTabContent(soft = false) {
  const root = findElement("#tab-content");
  if (state.tab === "phones") return renderPhones(root, soft);
  if (state.tab === "links") return soft ? null : renderLinks(root);
  if (state.tab === "chat") {
    if (soft) return null;
    if (!state.case.phones.some((phone) => phone.status === "gotowe" && phone.db_path)) {
      root.innerHTML = `<div class="warn-box">Rozmowa z Bielikiem będzie dostępna, gdy co najmniej jeden telefon w sprawie zostanie przetworzony.
        Dodaj telefon i kliknij „Przeprowadź ekstrakcję” w zakładce „Telefony”.</div>`;
      return null;
    }
    return renderChat(root);
  }
  const phone = state.case.phones.find((phone) => `phone-${phone.id}` === state.tab);
  if (phone) return renderPhone(root, phone, soft);
}

findElement("#new-case").onclick = async () => {
  const result = await modal({
    title: "Nowa sprawa", confirm: "Utwórz sprawę", focusField: true,
    html: `<label>Nazwa sprawy<input name="name" value="Nowa sprawa" required></label>
           <label>Opis <span class="hint small">(opcjonalnie – Bielik dostanie go jako kontekst)</span><textarea name="description" rows="3"></textarea></label>`,
  });
  if (!result) return;
  const createdCase = await api("/api/cases", { method: "POST", json: { name: result.name, description: result.description } });
  toast(`Utworzono sprawę „${createdCase.name}”`);
  await openCase(createdCase.id);
};

const caseForm = findElement("#case-edit");
findElement("#edit-case").onclick = () => {
  caseForm.name.value = state.case.name;
  caseForm.description.value = state.case.description || "";
  caseForm.hidden = false;
  findElement(".case-view").hidden = true;
  findElement("#edit-case").hidden = true;
  caseForm.name.focus();
};
const closeCaseForm = () => { caseForm.hidden = true; findElement(".case-view").hidden = false; findElement("#edit-case").hidden = false; };
findElement(".cancel", caseForm).onclick = closeCaseForm;
caseForm.onsubmit = async (event) => {
  event.preventDefault();
  try {
    await api(`/api/cases/${state.caseId}`, { method: "PATCH", json: { name: caseForm.name.value, description: caseForm.description.value } });
    closeCaseForm();
    toast("Zapisano zmiany sprawy");
    await refreshCase(false);
    loadCases();
  } catch (err) { toast(err.message, true); }
};

setupMenu(findElement("#case-more"));
findElement("#delete-case").onclick = async () => {
  const currentCase = state.case;
  const result = await modal({
    title: "Usunąć sprawę?", confirm: "Usuń sprawę", danger: true, requireText: currentCase.name,
    html: `<p>Sprawa <b>${escapeHtml(currentCase.name)}</b> zniknie z GUI razem z listą telefonów (${currentCase.phones.length}),
             ich oznaczeniami i notatkami oraz historią rozmowy z Bielikiem. <b>Tego nie da się cofnąć.</b></p>
           <p class="hint small">Bazy danych telefonów i ekstrakcje na dysku zostaną – można je dodać ponownie do innej sprawy.</p>`,
  });
  if (!result) return;
  await api(`/api/cases/${state.caseId}`, { method: "DELETE" });
  toast(`Usunięto sprawę „${currentCase.name}”`);
  state.caseId = null; localStorage.removeItem("caseId");
  findElement("#case").hidden = true; findElement("#welcome").hidden = false;
  loadCases();
};

function renderPhones(root, soft) {
  if (!soft || !findElement("#add-phone", root)) {
    root.innerHTML = "";
    root.appendChild(findElement("#tpl-phones").content.cloneNode(true));
    findElement("#add-phone", root).onclick = openAddPhone;
  }
  renderPhoneCards();
}

function openAddPhone() {
  const dialog = findElement("#modal");
  dialog.innerHTML = `<form method="dialog" class="modal-form add-phone">
      <h3>Dodaj telefon do sprawy</h3><div class="modal-body"></div>
      <p class="hint small mb-0">Po dodaniu telefon pojawi się na liście. Przetwarzanie uruchomisz przyciskiem „Przeprowadź ekstrakcję”.</p>
      <div class="line modal-actions"><button value="cancel" class="ghost cancel-btn">Zamknij</button></div></form>`;
  findElement(".modal-body", dialog).appendChild(findElement("#tpl-add-phone").content.cloneNode(true));
  dialog.onclose = null;
  setupDropzone(dialog);
  loadDetected(dialog);
  findElement("#path-add", dialog).onclick = async () => {
    const path = findElement("#path-input", dialog).value.trim();
    if (!path) return;
    try {
      await api(`/api/cases/${state.caseId}/phones`, { method: "POST", json: { path } });
      dialog.close();
      toast(path.toLowerCase().endsWith(".db") ? "Dodano gotową bazę telefonu" : "Dodano telefon – kliknij „Przeprowadź ekstrakcję”");
      await refreshCase();
    } catch (error) { toast(error.message, true); }
  };
  dialog.showModal();
}

async function loadDetected(dialog) {
  const box = findElement("#detected", dialog);
  if (!box) return;
  try {
    const items = await api("/api/detected");
    const usedPaths = new Set(state.case.phones.map((phone) => phone.source_path));
    const usedNames = new Set(state.case.phones.map((phone) => phone.name));
    box.innerHTML = items.length ? "" : '<p class="hint small">Nie znaleziono ekstrakcji w folderze data/.</p>';
    for (const item of items) {
      const already = usedPaths.has(item.path) || usedNames.has(item.name);
      const row = document.createElement("div");
      row.className = "detected-item";
      row.innerHTML = `<div><b>${escapeHtml(item.name)}</b><small>${escapeHtml(item.root)}</small></div>`;
      const button = document.createElement("button");
      button.type = "button";
      button.className = already ? "ghost small-btn" : "primary small-btn";
      button.textContent = already ? "już w sprawie" : "Dodaj";
      button.onclick = async () => {
        if (already && !(await confirmAgain(item))) return;
        try {
          await api(`/api/cases/${state.caseId}/phones`, { method: "POST", json: { path: item.path, name: item.name } });
          dialog.close();
          toast(`Dodano ${item.name} – kliknij „Przeprowadź ekstrakcję”`);
          await refreshCase();
        } catch (error) { toast(error.message, true); }
      };
      row.appendChild(button);
      box.appendChild(row);
    }
  } catch (error) { box.textContent = error.message; }
}

async function confirmAgain(item) {
  return modal({ title: `${item.name} jest już w sprawie`, confirm: "Dodaj drugi raz",
    html: "<p>Ten telefon już jest na liście. Dodanie go ponownie utworzy osobną kartę i osobne przetwarzanie od zera.</p>" });
}

const statusText = (phone) => `${STATUS_LABELS[phone.status] || phone.status}${phone.stage && ["błąd", "przerwane"].includes(phone.status) ? " · " + phone.stage : ""}${phone.error ? " – " + phone.error : ""}`;

state.editing = new Set();

function progressHtml(phone) {
  const percent = Math.round(phone.progress || 0);
  return `<div class="phone-progress">
      <div class="d-flex justify-content-between small"><span class="stage">${escapeHtml(phone.stage || "czeka w kolejce")}</span><b class="percent">${percent}%</b></div>
      <div class="progress" role="progressbar" aria-valuenow="${percent}" aria-valuemin="0" aria-valuemax="100">
        <div class="progress-bar progress-bar-striped progress-bar-animated" style="width:${Math.max(2, percent)}%"></div></div>
      <div class="steps small">${PIPELINE_STEPS.map(([limit, label], index) => {
        const next = PIPELINE_STEPS[index + 1]?.[0] ?? 101;
        return `<span class="${percent >= next ? "done" : percent >= limit ? "current" : ""}">${label}</span>`;
      }).join("")}</div>
    </div>`;
}

const PIPELINE_STEPS = [[3, "Ekstrakcja + ALEAPP"], [35, "Zdjęcia + OCR"], [65, "Nagrania"], [80, "Tłumaczenie"], [97, "Wspólne tabele"], [100, "Gotowe"]];

function renderPhoneCards() {
  const box = findElement("#phone-cards");
  if (!box) return;

  const shown = [...box.querySelectorAll(".phone-card")].map((card) => card.dataset.id).join(",");
  if (shown && shown === state.case.phones.map((phone) => String(phone.id)).join(",")) {
    for (const phone of state.case.phones) {
      const card = box.querySelector(`.phone-card[data-id="${phone.id}"]`);
      if (card.dataset.status !== phone.status && !state.editing.has(phone.id)) { card.replaceWith(phoneCard(phone)); continue; }
      findElement(".dot", card).className = `dot ${statusClass(phone.status)}`;
      const line = findElement(".status-line", card);
      line.textContent = statusText(phone);
      line.classList.toggle("error", phone.status === "błąd");
      const progress = card.querySelector(".phone-progress");
      if (progress) progress.outerHTML = progressHtml(phone);
    }
    return;
  }
  box.innerHTML = state.case.phones.length ? "" : '<div class="empty-phones card"><p class="mb-2"><b>Brak telefonów w sprawie.</b></p><p class="hint mb-0">Kliknij „+ Dodaj telefon” i wskaż folder ekstrakcji albo archiwum.</p></div>';
  for (const phone of state.case.phones) box.appendChild(phoneCard(phone));
}

function phoneCard(phone) {
  const card = document.createElement("div");
  card.className = `card phone-card rel-${phone.relation}`;
  card.dataset.id = phone.id;
  card.dataset.status = phone.status;
  const startable = Boolean(phone.extraction_root || /\.(zip|tar|tgz|gz|bz2|xz)$/i.test(phone.source_path || ""));
  const working = busy(phone);
  const failed = ["błąd", "przerwane"].includes(phone.status);
  const path = phone.db_path || phone.extraction_root || phone.source_path || "";
  const mainAction = phone.status === "dodany"
    ? `<button class="start primary">▶ Przeprowadź ekstrakcję</button>`
    : failed && startable ? `<button class="start primary">↻ Uruchom ponownie</button>`
    : working ? `<button class="open ghost small-btn">Podgląd logu</button>`
    : `<button class="open primary small-btn">Otwórz dane</button>`;
  card.innerHTML = `
    <div class="head"><span class="dot ${statusClass(phone.status)}"></span><b class="pname">${escapeHtml(phone.name)}</b></div>
    <div class="status-line ${phone.status === "błąd" ? "error" : ""}">${escapeHtml(statusText(phone))}</div>
    ${working ? progressHtml(phone) : ""}
    ${phone.status === "dodany" ? `<p class="small mb-0">Przetwarzanie: ekstrakcja → zdjęcia i OCR → nagrania → tłumaczenie → wspólne tabele. Zwykle kilkanaście minut; dane i rozmowa z Bielikiem będą dostępne po zakończeniu.</p>` : ""}
    <div class="view">
      <div class="field"><span class="label">Związek ze sprawą</span><span><span class="badge">${escapeHtml(phone.relation_label)}</span></span></div>
      <div class="field"><span class="label">Notatka śledczego</span>
        <p class="note-view ${phone.note ? "" : "empty-note"}">${escapeHtml(phone.note || "brak notatki")}</p></div>
      <div class="line card-actions">
        ${mainAction}
        <button class="edit quiet">${icon("edit")}<span>Edytuj</span></button>
        <div class="menu">
          <button class="more quiet" aria-haspopup="true" aria-label="Więcej">${icon("more")}</button>
          <div class="menu-list" hidden>
            ${phone.status === "gotowe" && startable ? '<button class="restart">Przetwórz ponownie od zera…</button>' : ""}
            ${working || phone.status === "dodany" ? "" : '<button class="log">Pokaż log przetwarzania</button>'}
            <button class="remove danger">Usuń ze sprawy…</button>
          </div>
        </div>
      </div>
    </div>
    <form class="card-edit" hidden>
      <span class="editing-badge">Edycja – zmiany zapiszą się dopiero po kliknięciu „Zapisz”</span>
      <label>Nazwa telefonu<input name="name" value="${escapeHtml(phone.name)}" required></label>
      <label>Związek ze sprawą<select name="relation">${Object.entries(state.case.relations)
        .map(([relationKey, relationLabel]) => `<option value="${relationKey}" ${relationKey === phone.relation ? "selected" : ""}>${escapeHtml(relationLabel)}</option>`).join("")}</select></label>
      <label>Notatka śledczego <span class="hint small">(Bielik ją zobaczy)</span>
        <textarea name="note" rows="3" placeholder="Np. dlaczego podejrzewamy powiązanie">${escapeHtml(phone.note)}</textarea></label>
      <div class="line"><button class="primary small-btn" type="submit">Zapisz</button><button type="button" class="ghost small-btn cancel">Anuluj</button></div>
    </form>
    <div class="hint small path" title="${escapeHtml(path)}">${escapeHtml(path.split("/").slice(-2).join("/"))}</div>`;
  const view = findElement(".view", card), form = findElement(".card-edit", card);
  const setEditing = (enabled) => {
    view.hidden = enabled; form.hidden = !enabled;
    if (enabled) { state.editing.add(phone.id); form.name.focus(); } else state.editing.delete(phone.id);
  };
  const openTab = (sub) => { if (sub) state.phoneSub[phone.id] = sub; state.tab = `phone-${phone.id}`; renderTabs(); renderTabContent(); };
  const open = card.querySelector(".open");
  if (open) open.onclick = () => openTab(working ? "log" : null);
  const log = card.querySelector(".log");
  if (log) log.onclick = () => openTab("log");
  const start = card.querySelector(".start");
  if (start) start.onclick = async () => {
    const confirmed = await modal({ title: `Przeprowadzić ekstrakcję – ${phone.name}?`, confirm: "▶ Uruchom",
      html: `<p>Ruszy pełne przetwarzanie: ekstrakcja danych, analiza zdjęć i OCR, transkrypcja nagrań i tłumaczenie.</p>
             <p class="hint small">Zwykle trwa kilkanaście do kilkudziesięciu minut i zajmie kartę graficzną. Postęp zobaczysz na karcie telefonu; możesz w tym czasie zamknąć przeglądarkę, ale nie serwer GUI.</p>` });
    if (!confirmed) return;
    try {
      await api(`/api/phones/${phone.id}/start`, { method: "POST" });
      toast(`Uruchomiono: ${phone.name}`);
      refreshCase();
    } catch (error) { toast(error.message, true); }
  };
  findElement(".edit", card).onclick = () => setEditing(true);
  findElement(".cancel", form).onclick = () => { form.reset(); setEditing(false); };
  form.onsubmit = async (event) => {
    event.preventDefault();
    try {
      await api(`/api/phones/${phone.id}`, { method: "PATCH", json: { name: form.name.value, relation: form.relation.value, note: form.note.value } });
      state.editing.delete(phone.id);
      toast(`Zapisano zmiany: ${form.name.value}`);
      await refreshCase(false);
      card.replaceWith(phoneCard(state.case.phones.find((candidate) => candidate.id === phone.id)));
      renderTabs();
    } catch (err) { toast(err.message, true); }
  };
  setupMenu(findElement(".more", card));
  const restart = card.querySelector(".restart");
  if (restart) restart.onclick = async () => {
    const confirmed = await modal({ title: `Przetworzyć ${phone.name} ponownie?`, confirm: "Uruchom ponownie",
      html: "<p>Pipeline ruszy od początku i utworzy nową bazę wyników. Może to potrwać kilka godzin.</p>" });
    if (!confirmed) return;
    try {
      await api(`/api/phones/${phone.id}/start`, { method: "POST" });
      toast(`Uruchomiono ponownie: ${phone.name}`);
      refreshCase();
    } catch (error) { toast(error.message, true); }
  };
  findElement(".remove", card).onclick = async () => {
    const confirmed = await modal({
      title: "Usunąć telefon ze sprawy?", confirm: "Usuń ze sprawy", danger: true,
      html: `<p>Telefon <b>${escapeHtml(phone.name)}</b> zniknie z tej sprawy razem z oznaczeniem związku i notatką.</p>
             <p class="hint small">Dane telefonu na dysku zostaną – można go dodać ponownie (gotową bazę bez ponownego przetwarzania).</p>`,
    });
    if (!confirmed) return;
    await api(`/api/phones/${phone.id}`, { method: "DELETE" });
    toast(`Usunięto ${phone.name} ze sprawy`);
    refreshCase();
  };
  return card;
}

function setupDropzone(root) {
  const zone = findElement("#dropzone", root);
  const dialog = root.tagName === "DIALOG" ? root : null;
  const finish = async (groups) => { if (dialog) dialog.close(); await confirmAndUpload(groups); };
  zone.ondragover = (event) => { event.preventDefault(); zone.classList.add("over"); };
  zone.ondragleave = () => zone.classList.remove("over");
  zone.ondrop = async (event) => {
    event.preventDefault();
    zone.classList.remove("over");
    const entries = [...event.dataTransfer.items].map((item) => item.webkitGetAsEntry?.()).filter(Boolean);
    const groups = [];
    toast("Odczytywanie upuszczonych plików…");
    for (const entry of entries) {
      try {
        groups.push([entry.name, entry.isDirectory ? await readDirectory(entry, "") : [{ file: await entryFile(entry), path: entry.name }]]);
      } catch (err) { toast(`${entry.name}: ${err.message}`, true); }
    }
    await finish(groups);
  };
  findElement("#pick-folder", root).onclick = () => findElement("#folder-input", root).click();
  findElement("#pick-archive", root).onclick = () => findElement("#archive-input", root).click();
  findElement("#folder-input", root).onchange = async (event) => {
    const groups = {};
    for (const file of event.target.files) {
      const [top, ...rest] = file.webkitRelativePath.split("/");
      (groups[top] ||= []).push({ file: file, path: rest.join("/") });
    }
    event.target.value = "";
    await finish(Object.entries(groups));
  };
  findElement("#archive-input", root).onchange = async (event) => {
    const groups = [...event.target.files].map((file) => [file.name, [{ file: file, path: file.name }]]);
    event.target.value = "";
    await finish(groups);
  };
}

const entryFile = (entry) => new Promise((resolve, fail) => entry.file(resolve, fail));

async function readDirectory(dirEntry, prefix) {
  const reader = dirEntry.createReader();
  const out = [];
  for (;;) {
    const batch = await new Promise((resolve, fail) => reader.readEntries(resolve, fail));
    if (!batch.length) break;
    for (const entry of batch) {
      const path = prefix ? `${prefix}/${entry.name}` : entry.name;
      if (entry.isDirectory) out.push(...(await readDirectory(entry, path)));
      else out.push({ file: await entryFile(entry), path });
    }
  }
  return out;
}

const formatGigabytes = (bytes) => `${(bytes / 1e9).toFixed(2)} GB`;

async function confirmAndUpload(groups) {
  groups = groups.filter(([, files]) => files.length);
  if (!groups.length) return;
  const rows = groups.map(([name, files]) => `<li><b>${escapeHtml(name)}</b> – ${files.length} plików, ${formatGigabytes(files.reduce((sum, entry) => sum + entry.file.size, 0))}</li>`).join("");
  const confirmed = await modal({
    title: groups.length > 1 ? `Dodać ${groups.length} telefony?` : "Dodać telefon?", confirm: "Prześlij",
    html: `<ul>${rows}</ul>
           <p>Dane zostaną skopiowane do <code>data/extractions/</code>. Nie zamykaj karty do końca przesyłania.
             Potem uruchomisz przetwarzanie przyciskiem „Przeprowadź ekstrakcję”.</p>
           <p class="hint small">Jeśli ekstrakcja leży już na tym komputerze, szybciej będzie dodać ją bez kopiowania.</p>`,
  });
  if (!confirmed) return;
  for (const [name, files] of groups) await uploadPhone(name, files).catch((err) => toast(`${name}: ${err.message}`, true));
}

async function uploadPhone(name, files) {
  if (!files.length) throw new Error("pusty folder");
  const bar = findElement("#upload-progress"), fill = bar?.querySelector(".progress-bar"), label = bar?.querySelector(".upload-label");
  const total = files.reduce((sum, entry) => sum + entry.file.size, 0);
  let done = 0, sent = 0;
  const show = () => {
    if (!bar) return;
    bar.hidden = false;
    fill.style.width = `${total ? (100 * done) / total : 100}%`;
    label.textContent = `${name}: ${sent}/${files.length} plików · ${(done / 1e9).toFixed(2)} / ${(total / 1e9).toFixed(2)} GB`;
  };
  show();
  uploading += 1;
  try {
  const upload = await api("/api/uploads", { method: "POST", json: { name } });
  const queue = [...files];
  const worker = async () => {
    while (queue.length) {
      const item = queue.shift();
      await api(`/api/uploads/${upload.id}?path=${encodeURIComponent(item.path)}`, { method: "PUT", body: item.file });
      done += item.file.size; sent += 1; show();
    }
  };
  await Promise.all([worker(), worker(), worker(), worker()]);
  await api(`/api/uploads/${upload.id}/finish`, { method: "POST", json: { case_id: state.caseId, name } });
  } finally { uploading -= 1; }
  if (bar) bar.hidden = true;
  toast(`Przesłano ${name} – kliknij „Przeprowadź ekstrakcję”`);
  await refreshCase();
}

const PHONE_SUBTABS = [["conversations", "Konwersacje"], ["topics", "Tematy rozmów"], ["calls", "Połączenia"],
  ["persons", "Osoby"], ["locations", "Lokalizacje"], ["clusters", "Skupiska miejsc"], ["recordings", "Nagrania"], ["images", "Zdjęcia"], ["traces", "Inne ślady"],
  ["log", "Log przetwarzania"]];

function renderPhone(root, phone, soft) {
  const ready = phone.status === "gotowe" && phone.db_path;
  const sub = ready ? (state.phoneSub[phone.id] || "conversations") : "log";
  if (soft && ready) return;
  state.phoneSub[phone.id] = sub;
  root.innerHTML = `
    <div class="line" style="justify-content:space-between;margin-bottom:10px">
      <div><b>${escapeHtml(phone.name)}</b> <span class="badge">${escapeHtml(phone.relation_label)}</span>
        <span class="hint small"> · ${escapeHtml(phone.status)}${phone.stage ? " · " + escapeHtml(phone.stage) : ""}</span></div>
      <div id="overview" class="hint small"></div>
    </div>
    ${busy(phone) ? `<div class="card mb-3">${progressHtml(phone)}<p class="hint small mb-0 mt-2">Dane telefonu i rozmowa z Bielikiem będą dostępne po zakończeniu przetwarzania.</p></div>` : ""}
    ${phone.status === "dodany" ? `<div class="warn-box mb-3">Telefon czeka na uruchomienie – wróć do zakładki „Telefony” i kliknij „Przeprowadź ekstrakcję”.</div>` : ""}
    <div class="subtabs">${PHONE_SUBTABS.map(([key, label]) => `<button data-key="${key}" class="${key === sub ? "active" : ""}" ${!ready && key !== "log" ? "disabled" : ""}>${label}</button>`).join("")}</div>
    <div id="phone-body"></div>`;
  root.querySelectorAll(".subtabs button").forEach((button) => {
    button.onclick = () => { state.phoneSub[phone.id] = button.dataset.key; renderPhone(root, phone, false); };
  });
  const body = findElement("#phone-body", root);
  if (ready) {
    api(`/api/phones/${phone.id}/overview`).then((overview) => {
      findElement("#overview", root).textContent = `${overview.messages} wiadomości · ${overview.calls} połączeń · ${overview.persons} osób · ${overview.locations} miejsc · ${overview.transcriptions} nagrań · ${overview.images} obrazów`;
    }).catch(() => {});
  }
  ({ conversations: viewConversations, topics: viewTopics, calls: viewCalls, persons: viewPersons,
     locations: viewLocations, clusters: viewClusters, recordings: viewRecordings, images: viewImages, traces: viewTraces, log: viewLog })[sub](body, phone);
}

async function viewLog(body, phone) {
  const data = await api(`/api/phones/${phone.id}/log`);
  body.innerHTML = `${data.error ? `<p class="status-line error">${escapeHtml(data.error)}</p>` : ""}
    <pre class="log">${escapeHtml(data.log || "Log pojawi się po rozpoczęciu przetwarzania.")}</pre>`;
  const pre = findElement("pre", body);
  pre.scrollTop = pre.scrollHeight;
}

const CONV_SORTS = {
  newest: ["Najnowsze", (first, second) => String(second.last || "").localeCompare(String(first.last || ""))],
  oldest: ["Najstarsze", (first, second) => cmpNullLast(first.first, second.first)],
  count: ["Najwięcej wiadomości", (first, second) => second.count - first.count],
  name: ["Nazwa A–Z", (first, second) => cmpNullLast(first.name || first.contact, second.name || second.contact)],
};

async function viewConversations(body, phone) {
  const convs = await api(`/api/phones/${phone.id}/conversations`);
  const options = state.convOpts[phone.id] ||= { query: "", sort: "newest", source: "" };
  const sources = [...new Set(convs.map((conversation) => conversation.source).filter(Boolean))].sort();
  body.innerHTML = `<div class="split"><div class="list">
      <div class="list-toolbar">
        <div class="search-row"><input type="search" class="filter" placeholder="Szukaj rozmowy…" value="${escapeHtml(options.query)}"><span class="count"></span></div>
        <div class="select-row">
          <select class="sort" aria-label="Sortowanie">${Object.entries(CONV_SORTS).map(([key, [label]]) => `<option value="${key}" ${key === options.sort ? "selected" : ""}>${label}</option>`).join("")}</select>
          <select class="source" aria-label="Aplikacja"><option value="">Aplikacje</option>${sources.map((source) => `<option ${source === options.source ? "selected" : ""}>${escapeHtml(source)}</option>`).join("")}</select>
        </div>
      </div><div class="items"></div></div>
    <div class="thread"><p class="hint thread-empty">Wybierz rozmowę z listy.</p></div></div>`;
  const items = findElement(".items", body), thread = findElement(".thread", body), count = findElement(".count", body);
  const draw = () => {
    items.innerHTML = "";
    const words = options.query.toLowerCase().split(/\s+/).filter(Boolean);
    const shown = convs
      .filter((conversation) => !options.source || conversation.source === options.source)
      .filter((conversation) => words.every((word) => `${conversation.name || ""} ${conversation.contact} ${conversation.source} ${conversation.preview}`.toLowerCase().includes(word)))
      .sort(CONV_SORTS[options.sort][1]);
    count.textContent = `${shown.length} z ${convs.length}`;
    for (const conversation of shown) {
      const element = document.createElement("div");
      const key = `${conversation.source}|${conversation.contact}`;
      element.className = `conv ${state.conv[phone.id] === key ? "active" : ""}`;
      element.innerHTML = `<b>${escapeHtml(conversation.name || conversation.contact || "(bez kontaktu)")}</b><small>${escapeHtml(conversation.source)} · ${conversation.count} wiad. · ${escapeHtml(conversation.last?.slice(0, 16) || "")}</small><small>${escapeHtml(conversation.preview)}</small>`;
      element.onclick = () => { state.conv[phone.id] = key; draw(); openThread(thread, phone, conversation); };
      items.appendChild(element);
    }
    if (!shown.length) items.innerHTML = '<p class="hint small" style="padding:10px">Brak rozmów.</p>';
  };
  findElement(".filter", body).oninput = (event) => { options.query = event.target.value; draw(); };
  findElement(".sort", body).onchange = (event) => { options.sort = event.target.value; draw(); };
  findElement(".source", body).onchange = (event) => { options.source = event.target.value; draw(); };
  draw();
  const current = convs.find((conversation) => `${conversation.source}|${conversation.contact}` === state.conv[phone.id]);
  if (current) openThread(thread, phone, current);
}

function highlight(html, words) {
  if (!words.length) return html;
  const pattern = new RegExp(`(${words.map((word) => escapeHtml(word).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "gi");

  return html.split(/(<[^>]+>)/).map((part) => (part.startsWith("<") ? part : part.replace(pattern, "<mark>$1</mark>"))).join("");
}

async function openThread(thread, phone, conv) {
  thread.innerHTML = '<p class="hint">Wczytywanie…</p>';
  const msgs = await api(`/api/phones/${phone.id}/messages?source=${encodeURIComponent(conv.source)}&contact=${encodeURIComponent(conv.contact)}`);
  thread.innerHTML = `<div class="thread-head">
      <div class="thread-title"><b>${escapeHtml(conv.name || conv.contact || "(bez kontaktu)")}</b><small>${escapeHtml(conv.source)}${conv.name ? ` · ${escapeHtml(conv.contact)}` : ""} · <span class="count"></span></small></div>
      <div class="segments" role="group" aria-label="Kierunek">${[["", "Wszystkie"], ["sent", "Wysłane"], ["received", "Odebrane"]].map(([value, label]) => `<button type="button" data-dir="${value}" class="${value ? "" : "active"}" aria-pressed="${!value}">${label}</button>`).join("")}</div>
      <input type="search" class="thread-search" placeholder="Szukaj w rozmowie…">
    </div><div class="bubbles"></div>`;
  let dir = "";
  const box = findElement(".bubbles", thread), count = findElement(".count", thread);
  const draw = () => {
    const words = findElement(".thread-search", thread).value.toLowerCase().split(/\s+/).filter(Boolean);
    box.innerHTML = "";
    let shown = 0;
    for (const message of msgs) {
      const haystack = `${message.body || ""} ${message.translated_text || ""} ${message.transcription || ""} ${message.transcription_translated || ""}`.toLowerCase();
      if (dir && (dir === "sent") !== (message.direction === "sent")) continue;
      if (words.length && !words.every((word) => haystack.includes(word))) continue;
      shown += 1;
      const element = document.createElement("div");
      element.className = `bubble ${message.direction === "sent" ? "sent" : ""}`;
      element.innerHTML = highlight(bubbleHtml(phone, message), words);
      box.appendChild(element);
    }
    count.textContent = shown === msgs.length ? `${msgs.length} wiad.` : `${shown} z ${msgs.length} wiad.`;
    if (!shown) box.innerHTML = '<p class="hint">Brak wiadomości dla tego filtru.</p>';
  };
  findElement(".thread-search", thread).oninput = draw;
  thread.querySelectorAll(".segments button").forEach((button) => {
    button.onclick = () => {
      dir = button.dataset.dir;
      thread.querySelectorAll(".segments button").forEach((other) => { other.classList.toggle("active", other === button); other.setAttribute("aria-pressed", String(other === button)); });
      draw();
    };
  });
  draw();
  box.scrollTop = box.scrollHeight;
}

function bubbleHtml(phone, message) {
  let html = escapeHtml(message.body || "");
  if (message.translated_text && message.translated_text !== message.body) html += `<div class="tr">PL: ${escapeHtml(message.translated_text)}</div>`;
  const local = message.attachment_in_extraction;
  if (local) {
    const url = fileUrl(phone.id, local);
    if ((message.type || "").startsWith("image/")) html += `<a href="${url}" target="_blank"><img src="${url}" alt="załącznik" loading="lazy"></a>`;
    else if ((message.type || "").startsWith("audio/")) html += `<audio controls preload="none" src="${url}"></audio>`;
    else html += `<div><a href="${url}" target="_blank">📎 ${escapeHtml(local.split("/").pop())}</a></div>`;
  } else if (message.attachment) {
    html += `<div class="hint small">📎 ${escapeHtml(message.attachment.split("/").pop())} (brak pliku w ekstrakcji)</div>`;
  }
  if (message.transcription) html += `<div class="tr">🎙 ${escapeHtml(message.transcription)}${message.transcription_translated && message.transcription_translated !== message.transcription ? `<br>PL: ${escapeHtml(message.transcription_translated)}` : ""}</div>`;
  const methods = message.method.split("+");
  const origin = methods.includes("adapter") ? (methods.includes("aleapp") ? "potwierdzone przez ALEAPP" : null)
    : methods.includes("aleapp") ? "znalezione tylko przez ALEAPP" : "znalezione tylko przez agenta";
  const status = [origin, message.notes, message.read_utc ? `odczytano ${message.read_utc.slice(0, 16)}` : null].filter(Boolean).join(" · ");
  html += `<div class="meta">${formatTime(message.time)}${status ? " · " + escapeHtml(status) : ""}</div>`;
  return html;
}

function cmpNullLast(first, second) {
  const firstEmpty = first === null || first === undefined || first === "", secondEmpty = second === null || second === undefined || second === "";
  if (firstEmpty || secondEmpty) return firstEmpty && secondEmpty ? 0 : firstEmpty ? 1 : -1;
  if (typeof first === "number" && typeof second === "number") return first - second;
  return String(first).localeCompare(String(second), "pl", { numeric: true, sensitivity: "base" });
}

const RELIABILITY_RANK = { wysoka: 0, "średnia": 1, niska: 2 };
const MAX_TABLE_ROWS = 2000;

function dataTable(body, key, { columns, rows, empty = "Brak danych.", filters = [], defaultSort = null }) {
  if (!rows.length) { body.innerHTML = `<p class="hint">${empty}</p>`; return; }
  const tableState = state.tables[key] ||= { query: "", sort: defaultSort ? defaultSort[0] : null, dir: defaultSort ? defaultSort[1] : 1, filterValues: {} };
  const selects = filters.map((filter, index) => {
    const values = [...new Set(rows.map(filter.value).filter((value) => value !== null && value !== undefined && value !== ""))]
      .sort((first, second) => cmpNullLast(filter.order ? filter.order(first) : first, filter.order ? filter.order(second) : second));
    return `<label class="small hint">${escapeHtml(filter.label)}
      <select data-filter="${index}"><option value="">wszystkie</option>${values.map((value) => `<option ${tableState.filterValues[index] === String(value) ? "selected" : ""}>${escapeHtml(value)}</option>`).join("")}</select></label>`;
  }).join("");
  body.innerHTML = `<div class="toolbar"><input class="search" placeholder="Szukaj w tabeli…" value="${escapeHtml(tableState.query)}">${selects}
      <span class="toolbar-end"><button type="button" class="quiet reset" hidden>Wyczyść filtry</button><span class="count hint small"></span></span></div>
    <div class="table-wrap"><table><thead><tr>${columns.map((column, index) =>
      `<th data-index="${index}" class="${column.sort ? "sortable" : ""}" title="${column.sort ? "Kliknij, aby sortować" : ""}">${escapeHtml(column.label)}<span class="arrow"></span></th>`).join("")}</tr></thead>
    <tbody></tbody></table></div>`;
  const tbody = findElement("tbody", body), count = findElement(".count", body);
  const searchText = rows.map((row) => columns.map((column) => String((column.text || column.sort || (() => ""))(row) ?? "")).join(" ").toLowerCase());
  const draw = () => {
    const words = tableState.query.toLowerCase().split(/\s+/).filter(Boolean);
    findElement(".reset", body).hidden = !tableState.query && !Object.values(tableState.filterValues).some(Boolean);
    const visible = rows.map((_, index) => index).filter((index) => words.every((word) => searchText[index].includes(word))
      && filters.every((filter, filterIndex) => !tableState.filterValues[filterIndex] || String(filter.value(rows[index]) ?? "") === tableState.filterValues[filterIndex]));
    if (tableState.sort !== null && columns[tableState.sort]?.sort) {
      const get = columns[tableState.sort].sort;
      visible.sort((firstIndex, secondIndex) => {
        const firstValue = get(rows[firstIndex]), secondValue = get(rows[secondIndex]);
        const firstEmpty = firstValue === null || firstValue === undefined || firstValue === "", secondEmpty = secondValue === null || secondValue === undefined || secondValue === "";
        if (firstEmpty || secondEmpty) return firstEmpty && secondEmpty ? 0 : firstEmpty ? 1 : -1;
        return cmpNullLast(firstValue, secondValue) * tableState.dir;
      });
    }
    tbody.innerHTML = visible.slice(0, MAX_TABLE_ROWS).map((index) => `<tr>${columns.map((column) => `<td>${column.html(rows[index]) ?? ""}</td>`).join("")}</tr>`).join("")
      || `<tr><td colspan="${columns.length}" class="hint">Brak wierszy dla tego filtru.</td></tr>`;
    count.textContent = `${visible.length} z ${rows.length}${visible.length > MAX_TABLE_ROWS ? ` (pokazano ${MAX_TABLE_ROWS})` : ""}`;
    body.querySelectorAll("th").forEach((header) => {
      findElement(".arrow", header).textContent = Number(header.dataset.index) === tableState.sort ? (tableState.dir > 0 ? " ▲" : " ▼") : "";
    });
  };
  findElement(".search", body).oninput = (event) => { tableState.query = event.target.value; draw(); };
  body.querySelectorAll("select[data-filter]").forEach((select) => { select.onchange = () => { tableState.filterValues[select.dataset.filter] = select.value; draw(); }; });
  body.querySelectorAll("th.sortable").forEach((header) => {
    header.onclick = () => { const index = Number(header.dataset.index); tableState.dir = tableState.sort === index ? -tableState.dir : 1; tableState.sort = index; draw(); };
  });
  findElement(".reset", body).onclick = () => {
    tableState.query = ""; tableState.filterValues = {}; findElement(".search", body).value = "";
    body.querySelectorAll("select[data-filter]").forEach((select) => { select.value = ""; });
    draw();
  };
  draw();
}

const badge = (reliability) => (reliability ? `<span class="badge ${escapeHtml(reliability)}">${escapeHtml(reliability)}</span>` : "");
const DIRECTIONS = { sent: "wysłana", received: "odebrana", incoming: "przychodzące", outgoing: "wychodzące",
  missed: "nieodebrane", rejected: "odrzucone", blocked: "zablokowane", other: "inne" };
const dirLabel = (direction) => DIRECTIONS[direction] || direction || "";

async function viewCalls(body, phone) {
  const calls = await api(`/api/phones/${phone.id}/calls`);
  dataTable(body, `calls-${phone.id}`, {
    rows: calls, empty: "Brak połączeń.", defaultSort: [0, -1],
    columns: [
      { label: "Czas lokalny", sort: (call) => call.time, html: (call) => formatTime(call.time) },
      { label: "Kierunek", sort: (call) => dirLabel(call.direction), html: (call) => escapeHtml(dirLabel(call.direction)) },
      { label: "Numer", sort: (call) => call.number, html: (call) => `<span class="num">${escapeHtml(call.number)}</span>` },
      { label: "Kontakt", sort: (call) => call.contact_name, html: (call) => escapeHtml(call.contact_name) },
      { label: "Czas trwania", sort: (call) => call.duration_s, html: (call) => (call.duration_s != null ? `${call.duration_s} s` : "") },
    ],
    filters: [{ label: "Kierunek", value: (call) => dirLabel(call.direction) }, { label: "Kontakt", value: (call) => call.contact_name || call.number }],
  });
}

async function viewPersons(body, phone) {
  const persons = await api(`/api/phones/${phone.id}/persons`);
  const kind = (person) => [person.phone && "telefon", person.email && "e-mail", person.handle && "login/JID", person.name && !person.phone && !person.email && !person.handle && "tylko imię"].filter(Boolean).join(", ");
  dataTable(body, `persons-${phone.id}`, {
    rows: persons, empty: "Brak osób.", defaultSort: [6, -1],
    columns: [
      { label: "Imię / nazwa", sort: (person) => person.name, html: (person) => escapeHtml(person.name) },
      { label: "Telefon", sort: (person) => person.phone, html: (person) => `<span class="num">${escapeHtml(person.phone)}</span>` },
      { label: "E-mail", sort: (person) => person.email, html: (person) => escapeHtml(person.email) },
      { label: "Login / JID", sort: (person) => person.handle, html: (person) => escapeHtml(person.handle) },
      { label: "Wiarygodność", sort: (person) => RELIABILITY_RANK[person.reliability], text: (person) => person.reliability, html: (person) => badge(person.reliability) },
      { label: "Metoda", sort: (person) => person.methods, html: (person) => `<span class="small">${escapeHtml(person.methods)}</span>` },
      { label: "Źródła", sort: (person) => person.sources.length, text: (person) => person.sources.join(" "),
        html: (person) => `<span class="small" title="${escapeHtml(person.sources.join("\n"))}">${person.sources.length} · ${escapeHtml(person.sources[0] || "")}</span>` },
    ],
    filters: [{ label: "Wiarygodność", value: (person) => person.reliability, order: (value) => RELIABILITY_RANK[value] },
      { label: "Metoda", value: (person) => person.methods }, { label: "Rodzaj danych", value: kind }, { label: "Źródło", value: (person) => person.sources[0] }],
  });
}

async function viewLocations(body, phone) {
  const locs = await api(`/api/phones/${phone.id}/locations`);
  dataTable(body, `locations-${phone.id}`, {
    rows: locs, empty: "Brak lokalizacji.",
    columns: [
      { label: "Czas lokalny", sort: (location) => location.time, html: (location) => formatTime(location.time) },
      { label: "Miejsce", sort: (location) => location.place || location.address, html: (location) => escapeHtml(location.place || location.address || "") },
      { label: "Współrzędne", sort: (location) => location.latitude, text: (location) => (location.latitude != null ? `${location.latitude} ${location.longitude}` : ""),
        html: (location) => (location.latitude != null ? `<span class="num">${location.latitude.toFixed(5)}, ${location.longitude.toFixed(5)}</span>` : "") },
      { label: "Wiarygodność", sort: (location) => RELIABILITY_RANK[location.reliability], text: (location) => location.reliability, html: (location) => badge(location.reliability) },
      { label: "Skąd", sort: (location) => location.found_by, text: (location) => `${location.found_by} ${location.source}`,
        html: (location) => `<span class="small">${escapeHtml(location.found_by)} · ${escapeHtml(location.source || "")}</span>` },
      { label: "Cytat / uzasadnienie", text: (location) => location.quote || location.reason,
        html: (location) => `<span class="small">${escapeHtml(location.quote || location.reason || "")}</span>` },
    ],
    filters: [{ label: "Wiarygodność", value: (location) => location.reliability, order: (value) => RELIABILITY_RANK[value] },
      { label: "Skąd", value: (location) => location.found_by },
      { label: "Ze współrzędnymi", value: (location) => (location.latitude != null ? "tak" : "nie") }],
  });
}

async function viewTraces(body, phone) {
  const traces = await api(`/api/phones/${phone.id}/traces`);
  dataTable(body, `traces-${phone.id}`, {
    rows: traces, empty: "Brak danych z ALEAPP dla tego telefonu.", defaultSort: [0, -1],
    columns: [
      { label: "Czas lokalny", sort: (trace) => trace.time, html: (trace) => formatTime(trace.time) },
      { label: "Rodzaj", sort: (trace) => trace.kind, html: (trace) => escapeHtml(trace.kind) },
      { label: "Kto", sort: (trace) => trace.who, html: (trace) => escapeHtml(trace.who) },
      { label: "Treść", text: (trace) => trace.text, html: (trace) => escapeHtml(trace.text) },
      { label: "Źródło", sort: (trace) => trace.source, html: (trace) => `<span class="small">${escapeHtml(trace.source)}</span>` },
    ],
    filters: [{ label: "Rodzaj", value: (trace) => trace.kind }, { label: "Źródło", value: (trace) => trace.source }],
  });
}

async function viewRecordings(body, phone) {
  const recs = await api(`/api/phones/${phone.id}/recordings`);
  dataTable(body, `recordings-${phone.id}`, {
    rows: recs, empty: "Brak nagrań.", defaultSort: [0, 1],
    columns: [
      { label: "Czas lokalny", sort: (recording) => recording.time, html: (recording) => formatTime(recording.time) },
      { label: "Aplikacja", sort: (recording) => recording.app, html: (recording) => escapeHtml(recording.app) },
      { label: "Nagranie", sort: (recording) => recording.name, html: (recording) => `${escapeHtml(recording.name)}${recording.path ? `<br><audio controls preload="none" src="${fileUrl(phone.id, recording.path)}"></audio>` : ""}` },
      { label: "Długość", sort: (recording) => recording.duration_s, html: (recording) => (recording.duration_s != null ? `${recording.duration_s} s` : "") },
      { label: "Transkrypcja", text: (recording) => recording.text || recording.error, html: (recording) => escapeHtml(recording.text || recording.error || "") },
      { label: "Tłumaczenie", text: (recording) => recording.translated_text, html: (recording) => escapeHtml(recording.translated_text || "") },
    ],
    filters: [{ label: "Aplikacja", value: (recording) => recording.app }, { label: "Język", value: (recording) => recording.language }],
  });
}

const IMAGE_PAGE = 60;
const SMALL_IMAGE_PX = 200;

async function viewImages(body, phone) {
  const images = await api(`/api/phones/${phone.id}/images`);
  if (!images.length) { body.innerHTML = `<p class="hint">Brak przeanalizowanych obrazów.</p>`; return; }
  const viewState = state.tables[`images-${phone.id}`] ||= { query: "", app: "", hideSmall: true, onlyText: false, onlyObjects: false, shown: IMAGE_PAGE };
  const apps = [...new Set(images.map((image) => image.app).filter(Boolean))].sort();
  const withOcr = images.filter((image) => image.ocr_text).length;
  const ocrDone = images.some((image) => image.ocr_text !== null && image.ocr_text !== undefined);
  body.innerHTML = `<div class="toolbar">
      <input class="search" placeholder="Szukaj w opisie, obiektach, tekście…" value="${escapeHtml(viewState.query)}">
      <label class="small hint">Aplikacja <select class="app-filter"><option value="">wszystkie</option>${apps.map((app) => `<option ${viewState.app === app ? "selected" : ""}>${escapeHtml(app)}</option>`).join("")}</select></label>
      <label class="small"><input type="checkbox" class="hide-small" ${viewState.hideSmall ? "checked" : ""}> ukryj ikony i miniatury (&lt; ${SMALL_IMAGE_PX} px)</label>
      <label class="small"><input type="checkbox" class="only-objects" ${viewState.onlyObjects ? "checked" : ""}> tylko z wykrytymi obiektami</label>
      <label class="small"><input type="checkbox" class="only-text" ${viewState.onlyText ? "checked" : ""} ${ocrDone ? "" : "disabled"}> tylko z tekstem (OCR)</label>
      <span class="count hint small"></span></div>
    ${ocrDone ? "" : `<p class="warn-box small">Tekst na obrazach (OCR) nie został jeszcze rozpoznany dla tego telefonu. Po zainstalowaniu Tesseracta uruchom: <code>python src/ocr.py "${escapeHtml(phone.db_path)}"</code></p>`}
    <p class="hint small">Opis obrazu generuje model BLIP (po angielsku, przetłumaczony przez Bielika), obiekty wykrywa YOLO, tekst odczytuje Tesseract${withOcr ? ` (tekst na ${withOcr} obrazach)` : ""}. To automatyczne wskazówki do przeglądu, nie ustalenia.</p>
    <div class="image-grid"></div><div class="line"><button class="ghost more" hidden>Pokaż więcej</button></div>`;
  const grid = findElement(".image-grid", body), count = findElement(".count", body), more = findElement(".more", body);
  const haystack = images.map((image) => [image.name, image.app, image.description, image.translated_text, image.labels, image.ocr_text].filter(Boolean).join(" ").toLowerCase());
  const visible = () => {
    const words = viewState.query.toLowerCase().split(/\s+/).filter(Boolean);
    return images.map((_, index) => index).filter((index) => {
      const image = images[index];
      if (viewState.app && image.app !== viewState.app) return false;
      if (viewState.hideSmall && Math.max(image.width || 0, image.height || 0) < SMALL_IMAGE_PX) return false;
      if (viewState.onlyText && !image.ocr_text) return false;
      if (viewState.onlyObjects && !image.labels) return false;
      return words.every((word) => haystack[index].includes(word));
    }).sort((first, second) => String(images[second].time || "").localeCompare(String(images[first].time || "")));
  };
  const card = (image, index) => `<figure class="image-card" data-index="${index}">
      <img loading="lazy" src="${fileUrl(phone.id, image.path)}" alt="${escapeHtml(image.translated_text || image.description || image.name)}">
      <figcaption>
        <div class="small hint">${formatTime(image.time)} · ${escapeHtml(image.app || "")} · ${image.width}×${image.height}${image.taken_utc ? " · wykonane" : ""}</div>
        <div>${escapeHtml(image.translated_text || image.description || "brak opisu")}</div>
        ${image.labels ? `<div class="small">Obiekty: ${escapeHtml(image.labels)}</div>` : ""}
        ${image.ocr_text ? `<div class="ocr small"><b>Tekst na obrazie:</b> ${escapeHtml(image.ocr_text)}</div>` : ""}
        ${image.latitude != null ? `<div class="small">GPS: ${Number(image.latitude).toFixed(5)}, ${Number(image.longitude).toFixed(5)}</div>` : ""}
      </figcaption></figure>`;
  const draw = () => {
    const indexes = visible();
    grid.innerHTML = indexes.slice(0, viewState.shown).map((index) => card(images[index], index)).join("") || `<p class="hint">Brak obrazów dla tego filtru.</p>`;
    count.textContent = `${indexes.length} z ${images.length}`;
    more.hidden = indexes.length <= viewState.shown;
    grid.querySelectorAll(".image-card img").forEach((element) => {
      element.onclick = () => {
        const image = images[Number(element.closest(".image-card").dataset.index)];
        modal({ title: image.name, cancel: null, confirm: "Zamknij", html: `<img class="image-full" src="${fileUrl(phone.id, image.path)}" alt="">
          <p>${escapeHtml(image.translated_text || "")}<br><span class="hint small">${escapeHtml(image.description || "")}</span></p>
          ${image.labels ? `<p class="small">Obiekty: ${escapeHtml(image.labels)}</p>` : ""}
          ${image.ocr_text ? `<pre class="ocr">${escapeHtml(image.ocr_text)}</pre>` : ""}
          <p class="hint small">${escapeHtml(image.path)}</p>` });
      };
    });
  };
  const reset = () => { viewState.shown = IMAGE_PAGE; draw(); };
  findElement(".search", body).oninput = (event) => { viewState.query = event.target.value; reset(); };
  findElement(".app-filter", body).onchange = (event) => { viewState.app = event.target.value; reset(); };
  findElement(".hide-small", body).onchange = (event) => { viewState.hideSmall = event.target.checked; reset(); };
  findElement(".only-text", body).onchange = (event) => { viewState.onlyText = event.target.checked; reset(); };
  findElement(".only-objects", body).onchange = (event) => { viewState.onlyObjects = event.target.checked; reset(); };
  more.onclick = () => { viewState.shown += IMAGE_PAGE; draw(); };
  draw();
}

async function viewTopics(body, phone) {
  let data;
  try { data = await api(`/api/phones/${phone.id}/topics`); } catch (error) { body.innerHTML = `<p class="status-line error">${escapeHtml(error.message)}</p>`; return; }
  if (data.status !== "gotowe") {
    body.innerHTML = `<div class="warn-box">${data.status === "błąd" ? `Błąd liczenia tematów: ${escapeHtml(data.stage)}` :
      `Liczenie tematów rozmów… <b>${escapeHtml(data.stage || "")}</b><br><span class="small">Jednorazowo: embeddingi wiadomości (na CPU) i nazwy tematów od Bielika. Możesz w tym czasie przeglądać inne zakładki.</span>`}</div>`;
    if (data.status !== "błąd") setTimeout(() => {
      if (state.tab === `phone-${phone.id}` && state.phoneSub[phone.id] === "topics" && document.body.contains(body)) viewTopics(body, phone);
    }, 2500);
    return;
  }
  if (!data.topics.length) { body.innerHTML = `<p class="hint">${escapeHtml(data.note || "Brak tematów.")}</p>`; return; }
  body.innerHTML = `<div class="line" style="justify-content:space-between;margin-bottom:8px">
      <span class="hint small">${data.texts} tekstów pogrupowanych według treści w ${data.topics.length} tematów (embeddingi bge-m3 + KMeans; nazwy nadał Bielik – to pomoc w przeglądzie, nie ustalenia).</span>
      <button class="ghost small-btn refresh">Przelicz tematy…</button></div><div class="topics"></div>`;
  const box = findElement(".topics", body);
  for (const topic of data.topics) {
    const element = document.createElement("details");
    element.className = "card topic";
    element.innerHTML = `<summary><b>${escapeHtml(topic.label)}</b> <span class="badge">${topic.count}</span>
        <span class="hint small"> ${escapeHtml((topic.first || "").slice(0, 10))} – ${escapeHtml((topic.last || "").slice(0, 10))}${topic.contacts.length ? " · " + escapeHtml(topic.contacts.join(", ")) : ""}</span>
        <div class="small">${escapeHtml(topic.description)}</div></summary>
      <div class="topic-texts">${topic.texts.map((entry) => `<div class="topic-text"><span class="hint small">${formatTime(entry.time)} · ${escapeHtml(entry.kind)} ${escapeHtml(dirLabel(entry.direction))} ${escapeHtml(entry.who || "")}</span><br>${escapeHtml(entry.text)}</div>`).join("")}</div>`;
    box.appendChild(element);
  }
  findElement(".refresh", body).onclick = async () => {
    const confirmed = await modal({ title: "Przeliczyć tematy?", confirm: "Przelicz",
      html: "<p>Tematy zostaną wyznaczone od nowa (embeddingi z pamięci podręcznej, nowe nazwy od Bielika). Potrwa to kilka minut.</p>" });
    if (!confirmed) return;
    await api(`/api/phones/${phone.id}/topics/refresh`, { method: "POST" });
    viewTopics(body, phone);
  };
}

const DAYPART_ORDER = ["noc", "rano", "popołudnie", "wieczór"];
const dominantDaypart = (cluster) => DAYPART_ORDER.reduce((best, daypart) => (cluster.dayparts[daypart] > (cluster.dayparts[best] || 0) ? daypart : best), "brak czasu");

async function viewClusters(body, phone) {
  const data = await api(`/api/phones/${phone.id}/clusters`);
  body.innerHTML = `<p class="hint small">Pozycje zgrupowane w promieniu 150 m (DBSCAN). Pora dnia według czasu lokalnego telefonu (${escapeHtml(data.zone || "nieznana strefa – UTC")}).</p><div class="cl-table"></div>`;
  dataTable(findElement(".cl-table", body), `clusters-${phone.id}`, {
    rows: data.clusters, empty: "Brak pozycji ze współrzędnymi.",
    columns: [
      { label: "Miejsce", sort: (cluster) => cluster.label, text: (cluster) => cluster.names.join(" "),
        html: (cluster) => `<b>${escapeHtml(cluster.label)}</b>${cluster.names.length > 1 ? `<br><span class="hint small">${escapeHtml(cluster.names.slice(1).join(" · "))}</span>` : ""}` },
      { label: "Współrzędne", sort: (cluster) => cluster.latitude, html: (cluster) => `<span class="num">${cluster.latitude.toFixed(5)}, ${cluster.longitude.toFixed(5)}</span>` },
      { label: "Pozycje", sort: (cluster) => cluster.count, html: (cluster) => `${cluster.count}${cluster.with_time < cluster.count ? `<br><span class="hint small">${cluster.with_time} z czasem</span>` : ""}` },
      { label: "Dni", sort: (cluster) => cluster.days, text: (cluster) => cluster.dates.join(" "), html: (cluster) => `${cluster.days}<br><span class="hint small">${escapeHtml(cluster.dates.slice(0, 3).join(", "))}${cluster.dates.length > 3 ? "…" : ""}</span>` },
      { label: "Pora dnia", sort: (cluster) => DAYPART_ORDER.indexOf(dominantDaypart(cluster)), text: (cluster) => dominantDaypart(cluster),
        html: (cluster) => DAYPART_ORDER.filter((daypart) => cluster.dayparts[daypart]).map((daypart) => `${daypart} ${cluster.dayparts[daypart]}`).join("<br>") || '<span class="hint small">brak czasu</span>' },
      { label: "Okres (czas lokalny)", sort: (cluster) => cluster.first, html: (cluster) => (cluster.first ? `${formatTime(cluster.first)}<br>${formatTime(cluster.last)}` : '<span class="hint small">bez czasu</span>') },
      { label: "Wiarygodność", sort: (cluster) => RELIABILITY_RANK[cluster.reliability], text: (cluster) => cluster.reliability, html: (cluster) => badge(cluster.reliability) },
    ],
    filters: [{ label: "Wiarygodność", value: (cluster) => cluster.reliability, order: (value) => RELIABILITY_RANK[value] },
      { label: "Pora dnia", value: dominantDaypart }, { label: "Więcej niż 1 dzień", value: (cluster) => (cluster.days > 1 ? "tak" : "nie") }],
  });
}

function drawNetwork(container, network) {
  const width = Math.max(700, container.clientWidth || 900);
  const phones = network.nodes.filter((node) => node.kind === "phone");
  const contacts = network.nodes.filter((node) => node.kind === "contact");
  const shared = contacts.filter((node) => node.shared).sort((first, second) => second.interactions - first.interactions);
  const owner = {};
  for (const edge of network.edges) if (!edge.direct) (owner[edge.target] ||= []).push(edge.source);
  const PER_PHONE = 14;
  const privateBy = Object.fromEntries(phones.map((phone) => [phone.id, contacts
    .filter((node) => !node.shared && owner[node.id]?.[0] === phone.id).sort((first, second) => second.interactions - first.interactions)]));
  const fanCount = Math.max(1, ...Object.values(privateBy).map((list) => Math.min(list.length, PER_PHONE)));
  const height = Math.max(460, shared.length * 38 + 220, fanCount * 30 + 140);
  const position = {};
  const centerY = height / 2;
  if (phones.length <= 2) {
    phones.forEach((phone, index) => { position[phone.id] = { x: phones.length === 1 ? width * 0.35 : index === 0 ? width * 0.3 : width * 0.7, y: centerY, side: index === 0 ? -1 : 1 }; });
  } else {
    phones.forEach((phone, index) => {
      const angle = (2 * Math.PI * index) / phones.length - Math.PI / 2;
      position[phone.id] = { x: width / 2 + Math.cos(angle) * width * 0.28, y: centerY + Math.sin(angle) * height * 0.32, side: Math.cos(angle) < 0 ? -1 : 1 };
    });
  }
  shared.forEach((node, index) => {
    const linked = (owner[node.id] || []).map((id) => position[id]).filter(Boolean);
    const x = linked.reduce((sum, point) => sum + point.x, 0) / Math.max(1, linked.length);
    position[node.id] = { x: phones.length <= 2 ? width / 2 : x, y: centerY + 30 + index * 38 - (shared.length > 3 ? (shared.length - 3) * 19 : 0), side: 0 };
  });
  const hidden = {};
  for (const phone of phones) {
    const list = privateBy[phone.id], shown = list.slice(0, PER_PHONE), base = position[phone.id];
    hidden[phone.id] = list.length - shown.length;
    shown.forEach((node, index) => {
      const spread = Math.min(130, 20 * shown.length) * Math.PI / 180;
      const angle = (shown.length === 1 ? 0 : -spread / 2 + (spread * index) / (shown.length - 1));
      const radius = 160 + (index % 2) * 45;
      const y = base.y + Math.sin(angle) * radius;
      position[node.id] = { x: base.x + base.side * Math.cos(angle) * radius, y: Math.min(height - 40, Math.max(30, y)), side: base.side };
    });
  }
  const visibleEdges = network.edges.filter((edge) => position[edge.source] && position[edge.target]);
  const maxWeight = Math.max(1, ...visibleEdges.filter((edge) => !edge.direct).map((edge) => edge.weight));
  const svgEdges = visibleEdges.map((edge) => {
    const from = position[edge.source], to = position[edge.target];
    if (edge.direct) {
      const lift = Math.max(70, shared.length * 19 + 50);
      const controlX = (from.x + to.x) / 2, controlY = Math.min(from.y, to.y) - lift * 2;
      return `<g><path d="M ${from.x} ${from.y} Q ${controlX} ${controlY} ${to.x} ${to.y}" class="net-direct" fill="none"><title>Bezpośrednia komunikacja: ${edge.messages} identycznych wiadomości wysłanych w jednym telefonie i odebranych w drugim</title></path>
        <text x="${controlX}" y="${(from.y + to.y) / 2 - lift - 10}" text-anchor="middle" class="net-direct-label">${edge.messages} wiadomości bezpośrednio między telefonami</text></g>`;
    }
    const strokeWidth = (1 + 4 * Math.log1p(edge.weight) / Math.log1p(maxWeight)).toFixed(1);
    const dashed = !edge.messages && !edge.calls;
    return `<line x1="${from.x}" y1="${from.y}" x2="${to.x}" y2="${to.y}" class="net-edge ${dashed ? "dashed" : ""}" stroke-width="${strokeWidth}">
      <title>${edge.messages} wiad., ${edge.calls} poł.${edge.in_contacts ? ", zapisany w kontaktach" : ""}</title></line>`;
  }).join("");
  const svgNodes = network.nodes.filter((node) => position[node.id]).map((node) => {
    const point = position[node.id], phone = node.kind === "phone";
    const radius = phone ? 20 : node.shared ? 9 : 6;
    const anchor = phone ? "middle" : point.side < 0 ? "end" : point.side > 0 ? "start" : "middle";
    const dx = phone ? 0 : point.side < 0 ? -radius - 5 : point.side > 0 ? radius + 5 : 0;
    const dy = phone ? radius + 18 : point.side === 0 ? -radius - 5 : 4;
    const title = phone ? `${node.label}${node.own_number ? ` – numer konta WhatsApp: ${node.own_number}` : ""}`
      : `${node.names.join(", ") || "bez nazwy"} (…${node.key})${node.shared ? ` – wspólny dla ${node.phones} telefonów` : ""}; ${node.interactions} wiad./poł.`;
    return `<g class="net-node ${phone ? "phone" : node.shared ? "shared" : "own"}"><circle cx="${point.x}" cy="${point.y}" r="${radius}"><title>${escapeHtml(title)}</title></circle>
      <text x="${point.x + dx}" y="${point.y + dy}" text-anchor="${anchor}" class="net-label ${phone ? "phone" : ""}">${escapeHtml(node.label)}</text>
      ${phone && node.own_number ? `<text x="${point.x}" y="${point.y + radius + 34}" text-anchor="middle" class="net-sub">WhatsApp: ${escapeHtml(node.own_number)}</text>` : ""}</g>`;
  }).join("");
  const more = phones.filter((phone) => hidden[phone.id] > 0).map((phone) => {
    const point = position[phone.id];
    return `<text x="${point.x + point.side * 120}" y="${height - 14}" text-anchor="middle" class="net-sub">+${hidden[phone.id]} rzadszych kontaktów</text>`;
  }).join("");
  container.innerHTML = `<svg viewBox="0 0 ${width} ${height}" class="network" style="height:${height}px">${svgEdges}${svgNodes}${more}</svg>
    <div class="net-legend small">
      <span><i class="lg phone"></i> telefon w sprawie</span><span><i class="lg shared"></i> kontakt wspólny dla kilku telefonów</span>
      <span><i class="lg own"></i> kontakt jednego telefonu</span><span><i class="lg direct"></i> bezpośrednia komunikacja (dowód: te same wiadomości w obu telefonach)</span>
      <span><i class="lg dashed"></i> tylko w książce adresowej</span></div>
    ${network.skipped_service.length ? `<p class="hint small mb-0">Pominięto numery usługowe operatora: ${escapeHtml(network.skipped_service.join(", "))}.</p>` : ""}`;
}

async function renderLinks(root) {
  root.innerHTML = '<p class="hint">Liczenie powiązań…</p>';
  const data = await api(`/api/cases/${state.caseId}/links`);
  const ids = data.shared_identifiers, places = data.shared_places;
  const ready = state.case.phones.filter((phone) => phone.status === "gotowe").length;
  const relation = Object.fromEntries(state.case.phones.map((phone) => [phone.name, phone.relation_label]));
  root.innerHTML = `
    <div class="warn-box">Powiązania wyliczone automatycznie z danych (bez modelu). Telefony oznaczone jako
      „możliwe podejrzenie” traktuj jako hipotezę – wspólny kontakt nie oznacza jeszcze związku ze sprawą.</div>
    <h2>Sieć kontaktów</h2>
    <p class="hint small">Na grafie są tylko kontakty, z którymi była wymiana wiadomości lub połączeń (oraz numery zapisane w kilku telefonach).
      Bezpośredni kontakt między telefonami jest wykrywany po identycznych wiadomościach wysłanych w jednym i odebranych w drugim w ciągu 10 minut.
      Najedź na element, aby zobaczyć szczegóły.</p>
    <div id="l-direct"></div>
    <div id="l-network" class="card network-box"><p class="hint">Rysowanie sieci…</p></div>
    <h2>Wspólne numery i identyfikatory</h2><div id="l-ids"></div>
    <h2>Wspólne skupiska miejsc</h2><div id="l-clusters"></div>
    <h2>Wspólne miejsca (pojedyncze pozycje)</h2><div id="l-places"></div>`;
  api(`/api/cases/${state.caseId}/network`).then((network) => {
    const box = findElement("#l-network", root);
    if (box) (network.nodes.length ? drawNetwork(box, network) : (box.innerHTML = '<p class="hint">Brak danych o kontaktach.</p>'));
    const direct = findElement("#l-direct", root);
    const names = Object.fromEntries(state.case.phones.map((phone) => [phone.id, phone.name]));
    if (direct) direct.innerHTML = network.direct.map((link) => `<div class="card direct-card mb-3">
        <b>${escapeHtml(names[link.phone_a])} ↔ ${escapeHtml(names[link.phone_b])}: bezpośrednia komunikacja – ${link.count} wiadomości</b>
        <div class="small hint">${escapeHtml(names[link.phone_b])} jest zapisany w ${escapeHtml(names[link.phone_a])} pod numerem ${escapeHtml(link.number_of_b_in_a || "?")};
          ${escapeHtml(names[link.phone_a])} w ${escapeHtml(names[link.phone_b])} pod numerem ${escapeHtml(link.number_of_a_in_b || "?")}.</div>
        <ul class="small mb-0 mt-1">${link.examples.map((example) => `<li>${formatTime(example.time)} · od ${escapeHtml(example.from)}: „${escapeHtml(example.text)}”</li>`).join("")}</ul></div>`).join("");
  }).catch((error) => { const box = findElement("#l-network", root); if (box) box.textContent = error.message; });
  api(`/api/cases/${state.caseId}/shared-clusters`).then((shared) => {
    const box = findElement("#l-clusters", root);
    if (!box) return;
    dataTable(box, `links-clusters-${state.caseId}`, {
      rows: shared, empty: ready < 2 ? "Dodaj co najmniej dwa przetworzone telefony." : "Brak wspólnych skupisk.", defaultSort: [2, -1],
      columns: [
        { label: "Telefon A", sort: (entry) => entry.cluster_a.label, text: (entry) => `${entry.phone_a} ${entry.cluster_a.label}`,
          html: (entry) => `<b>${escapeHtml(entry.phone_a)}</b>: ${escapeHtml(entry.cluster_a.label)}<br><span class="hint small">${entry.cluster_a.count} poz., ${entry.cluster_a.days} dni · ${badge(entry.cluster_a.reliability)}</span>` },
        { label: "Telefon B", sort: (entry) => entry.cluster_b.label, text: (entry) => `${entry.phone_b} ${entry.cluster_b.label}`,
          html: (entry) => `<b>${escapeHtml(entry.phone_b)}</b>: ${escapeHtml(entry.cluster_b.label)}<br><span class="hint small">${entry.cluster_b.count} poz., ${entry.cluster_b.days} dni · ${badge(entry.cluster_b.reliability)}</span>` },
        { label: "Wspólne dni", sort: (entry) => entry.common_dates.length, text: (entry) => entry.common_dates.join(" "),
          html: (entry) => (entry.common_dates.length ? `<b>${entry.common_dates.length}</b><br><span class="small">${escapeHtml(entry.common_dates.join(", "))}</span>` : '<span class="hint small">brak</span>') },
        { label: "Odległość", sort: (entry) => entry.distance_km, html: (entry) => `${Math.round(entry.distance_km * 1000)} m` },
      ],
      filters: [{ label: "Wspólne dni", value: (entry) => (entry.common_dates.length ? "tak" : "nie") }],
    });
  });
  const empty = ready < 2 ? "Dodaj co najmniej dwa przetworzone telefony." : null;
  const total = (entry, key) => entry.phones.reduce((sum, phone) => sum + phone[key], 0);
  dataTable(findElement("#l-ids", root), `links-ids-${state.caseId}`, {
    rows: ids, empty: empty || "Brak wspólnych numerów.", defaultSort: [3, -1],
    columns: [
      { label: "Numer (ostatnie 9 cyfr)", sort: (entry) => entry.key, text: (entry) => `${entry.key} ${entry.raw.join(" ")}`,
        html: (entry) => `<span class="num">…${escapeHtml(entry.key)}</span><br><span class="hint small">${escapeHtml(entry.raw.join(", "))}</span>` },
      { label: "Nazwy", sort: (entry) => entry.labels[0], text: (entry) => entry.labels.join(" "), html: (entry) => escapeHtml(entry.labels.join(", ")) },
      { label: "Telefony", sort: (entry) => entry.phones.length, text: (entry) => entry.phones.map((phone) => phone.phone).join(" "),
        html: (entry) => entry.phones.map((phone) => `<b>${escapeHtml(phone.phone)}</b>: ${phone.messages} wiad., ${phone.calls} poł.${phone.in_contacts ? ", w kontaktach" : ""}`).join("<br>") },
      { label: "Wiadomości + połączenia", sort: (entry) => total(entry, "messages") + total(entry, "calls"),
        html: (entry) => `${total(entry, "messages")} wiad. · ${total(entry, "calls")} poł.` },
    ],
    filters: [{ label: "Telefon", value: (entry) => (entry.phones.length > 2 ? "3+ telefony" : entry.phones.map((phone) => phone.phone).sort().join(" + ")) },
      { label: "W kontaktach", value: (entry) => (entry.phones.some((phone) => phone.in_contacts) ? "tak" : "nie") }],
  });
  dataTable(findElement("#l-places", root), `links-places-${state.caseId}`, {
    rows: places, empty: empty || "Brak wspólnych miejsc.", defaultSort: [2, 1],
    columns: [
      { label: "Telefon A", sort: (entry) => entry.point_a.time, text: (entry) => `${entry.phone_a} ${entry.point_a.place} ${entry.point_a.reliability}`,
        html: (entry) => `<b>${escapeHtml(entry.phone_a)}</b>: ${escapeHtml(entry.point_a.place || "pozycja")}<br><span class="hint small">${escapeHtml(entry.point_a.time || "bez czasu")} · ${badge(entry.point_a.reliability)}</span>` },
      { label: "Telefon B", sort: (entry) => entry.point_b.time, text: (entry) => `${entry.phone_b} ${entry.point_b.place} ${entry.point_b.reliability}`,
        html: (entry) => `<b>${escapeHtml(entry.phone_b)}</b>: ${escapeHtml(entry.point_b.place || "pozycja")}<br><span class="hint small">${escapeHtml(entry.point_b.time || "bez czasu")} · ${badge(entry.point_b.reliability)}</span>` },
      { label: "Zgodność", sort: (entry) => (entry.same_name ? -1 : entry.distance_km), text: (entry) => (entry.same_name ? "ta sama nazwa" : `${entry.distance_km} km`),
        html: (entry) => (entry.same_name ? "ta sama nazwa" : `${entry.distance_km} km od siebie`) },
    ],
    filters: [{ label: "Zgodność", value: (entry) => (entry.same_name ? "ta sama nazwa" : "bliska odległość") },
      { label: "Wiarygodność (najsłabsza)", value: (entry) => [entry.point_a.reliability, entry.point_b.reliability].sort((first, second) => RELIABILITY_RANK[second] - RELIABILITY_RANK[first])[0],
        order: (value) => RELIABILITY_RANK[value] },
      { label: "Związek telefonu B", value: (entry) => relation[entry.phone_b] }],
  });
}

const ANSWER_METHODS = [
  { pattern: /^Streszczenie \(|Streszczenie napisał model/, key: "mixed", label: "Bielik · streszczenie", title: "Bielik przeczytał wszystkie wskazane wiadomości i je streścił." },
  { pattern: /Wpisy wyszukano w bazie/, key: "code", label: "Bielik · wpisy z bazy", title: "Wpisy wyszukano w bazie zapytaniem, odpowiedź napisał Bielik." },
  { pattern: /Zdania napisał Bielik|Przeszukano cały indeks|nie znalazłem odpowiedzi na to pytanie/, key: "rag", label: "Bielik · RAG", title: "Wpisy znalazł indeks RAG, odpowiedź napisał Bielik." },
];
const CHAT_EXAMPLES = ["Ile osób jest w kontaktach?", "Do kogo należy telefon A16?", "Czy ktoś groził?", "Czy telefony są powiązane?", "Kto usunął wiadomości?", "Co było w schowku?"];
const LIST_LIMIT = 12;
const answerMethod = (text) => ANSWER_METHODS.find((method) => method.pattern.test(text));
const inlineHtml = (text) => escapeHtml(text)
  .replace(/„([^”]*)”/g, '<q class="quoted">$1</q>')
  .replace(/\[#(\d+)\]/g, '<button type="button" class="source-chip" data-source="$1">$1</button>')
  .replace(/ → /g, ' <span class="arrow-to">→</span> ');

function itemHtml(line) {
  const text = line.replace(/^- /, "");
  const timed = text.match(/^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})(:\d{2})?: ([\s\S]*)$/) || text.match(/^(bez czasu)()(): ([\s\S]*)$/);
  if (!timed) return `<li>${inlineHtml(text)}</li>`;
  const message = timed[4].match(/^([^:„]{1,80} → [^:„]{1,80}): ([\s\S]*)$/);
  const content = message ? `<div class="who">${inlineHtml(message[1])}</div><div>${inlineHtml(message[2])}</div>` : `<div>${inlineHtml(timed[4])}</div>`;
  return `<li class="event"><time><b>${escapeHtml(timed[2])}</b>${timed[3] ? `<small>${escapeHtml(timed[3])}</small>` : ""}<span>${escapeHtml(timed[1])}</span></time><div>${content}</div></li>`;
}

function listHtml(lines) {
  const visible = lines.slice(0, LIST_LIMIT).map(itemHtml).join(""), rest = lines.slice(LIST_LIMIT);
  return `<ul class="answer-list">${visible}</ul>${rest.length ? `<details class="more-items"><summary>Pokaż pozostałe ${rest.length}</summary><ul class="answer-list">${rest.map(itemHtml).join("")}</ul></details>` : ""}`;
}

const IMAGE_MARK = "@@obraz ";
const withoutImageMarks = (text) => text.split("\n").filter((line) => !line.startsWith(IMAGE_MARK)).join("\n").trimEnd();

function answerHtml(text) {
  const method = answerMethod(text);
  const notes = [], sources = [], blocks = [], found = [], pictures = [];
  let list = [], missed = null;
  const flush = () => { if (list.length) { if (missed) { blocks.push(`<details class="more-items missed"><summary>${escapeHtml(missed)}</summary>${listHtml(list)}</details>`); missed = null; } else blocks.push(listHtml(list)); list = []; } };
  const merged = text.split("\n").reduce((lines, line) => {
    const quoteOpen = lines.length && (lines[lines.length - 1].split("„").length > lines[lines.length - 1].split("”").length);
    if (quoteOpen) lines[lines.length - 1] += ` ${line}`; else lines.push(line);
    return lines;
  }, []);
  merged.forEach((raw, index) => {
    const line = raw.trim();
    const source = line.match(/^#(\d+) (.*)$/);
    if (!line || /^Źródła( \(dosłownie z bazy\))?:$/.test(line)) return;
    if (line.startsWith(IMAGE_MARK)) { try { pictures.push(JSON.parse(line.slice(IMAGE_MARK.length))); } catch (error) { /* uszkodzony znacznik */ } return; }
    if (source) { sources.push(`<li id="source-${source[1]}" data-source="${source[1]}"><span class="source-chip static">${source[1]}</span><span>${inlineHtml(source[2].replace(/^- /, ""))}</span></li>`); return; }
    if (/Odpowiedź złożona przez kod|Zdania napisał Bielik|Streszczenie napisał model|kategorię przypisał Bielik|Przeszukano cały indeks|^Usunięto \d+ zdań|^Literówki odczytano|Godziny w czasie telefonu/.test(line)) { notes.push(line); return; }
    if (line.startsWith("· ")) { found.push(`- ${line.slice(2)}`); return; }
    if (/^Znalezione wpisy \(\d+\):$/.test(line) || line === "Pozostałe są na liście znalezionych wpisów.") return;
    if (line.startsWith("- ")) { list.push(line); return; }
    flush();
    if (/^Znalezione, nieopisane przez Bielika/.test(line)) { missed = line.replace(/:$/, ""); return; }
    const next = (merged.slice(index + 1).find((other) => other.trim()) || "").trim();
    const heading = line.match(/^===\s*(.*?)\s*(?:===)?$/);
    if (heading || (/^[A-ZĄĆĘŁŃÓŚŹŻ]{4}/.test(line) && line === line.toUpperCase()) || /^[A-ZĄĆĘŁŃÓŚŹŻ][A-ZĄĆĘŁŃÓŚŹŻ ,]{5,}\(/.test(line)) blocks.push(`<h6>${inlineHtml(heading ? heading[1] : line)}</h6>`);
    else if (next.startsWith("- ") && line.length < 140) blocks.push(`<p class="lead-line">${inlineHtml(line)}</p>`);
    else blocks.push(`<p>${inlineHtml(line)}</p>`);
  });
  flush();
  return `<div class="answer-head"><span class="answer-name">Bielik</span>${method ? `<span class="method ${method.key}" title="${method.title}">${method.label}</span>` : ""}
      <button type="button" class="copy-answer" title="Kopiuj odpowiedź" aria-label="Kopiuj odpowiedź">${icon("copy")}</button></div>
    <div class="answer-body">${blocks.join("")}</div>
    ${pictures.length ? `<div class="answer-images">${pictures.map((picture) => `<figure><img loading="lazy" src="${fileUrl(picture.phone, picture.path)}"
        data-name="${escapeHtml(picture.name)}" data-device="${escapeHtml(picture.device || "")}" alt="${escapeHtml(picture.name)}"><figcaption>${escapeHtml(picture.name)}</figcaption></figure>`).join("")}</div>` : ""}
    ${sources.length ? `<details class="sources"><summary>Źródła z bazy (${sources.length})</summary><ul>${sources.join("")}</ul></details>` : ""}
    ${found.length ? `<details class="sources found"><summary>Wszystkie znalezione wpisy (${found.length})</summary>${listHtml(found)}</details>` : ""}
    ${notes.length ? `<div class="answer-notes">${notes.map((note) => `<div>${inlineHtml(note)}</div>`).join("")}</div>` : ""}`;
}

function wireAnswer(element, text) {
  findElement(".copy-answer", element).onclick = async () => {
    try { await navigator.clipboard.writeText(withoutImageMarks(text)); toast("Skopiowano odpowiedź"); } catch (error) { toast("Nie udało się skopiować", true); }
  };
  element.querySelectorAll(".answer-images img").forEach((image) => {
    image.onclick = () => modal({ title: image.dataset.name, cancel: null, confirm: "Zamknij",
      html: `<img class="image-full" src="${image.src}" alt=""><p class="hint small">${escapeHtml(image.dataset.device)}</p>` });
    image.onerror = () => { image.closest("figure").classList.add("missing"); image.alt = "plik niedostępny"; };
  });
  element.querySelectorAll("button.source-chip").forEach((chip) => {
    chip.onclick = () => {
      const details = findElement(".sources", element), target = details && findElement(`li[data-source="${chip.dataset.source}"]`, details);
      if (!target) return;
      details.open = true;
      target.scrollIntoView({ block: "center", behavior: "smooth" });
      target.classList.add("flash");
      setTimeout(() => target.classList.remove("flash"), 1600);
    };
  });
}

state.chats = {};
state.periods = {};
const chatBusy = (caseId) => Boolean(state.chats[caseId]);
const chatVisible = (caseId) => state.tab === "chat" && state.caseId === caseId && findElement("#chat-log");

function updateLiveAnswer(caseId) {
  if (!chatVisible(caseId)) return;
  const element = findElement("#chat-live"), log = findElement("#chat-log");
  if (!element) return;
  const chat = state.chats[caseId] || {};
  const text = chat.text || "";
  element.className = `msg assistant ${text ? "" : "thinking"}`;
  if (text) { element.innerHTML = answerHtml(text); wireAnswer(element, text); }
  else element.innerHTML = `<span class="dots"><i></i><i></i><i></i></span> ${escapeHtml(chat.status || "Szukam w danych…")}`;
  log.scrollTop = log.scrollHeight;
}

async function askBielik(caseId, question) {
  const period = state.periods[caseId] || { from: "", to: "", auto: true };
  state.chats[caseId] = { text: "", status: "", local: true };
  renderTabs();
  let error = null;
  try {
    const response = await fetch(`/api/cases/${caseId}/chat`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: question, date_from: period.from || null, date_to: period.to || null, auto_period: period.auto }),
    });
    if (!response.ok) throw new Error((await response.json()).error);

    const reader = response.body.getReader(), decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop();
      for (const line of lines) {
        if (!line.trim()) continue;
        const event = JSON.parse(line);
        if (event.status !== undefined) state.chats[caseId].status = event.status;
        if (event.text !== undefined) state.chats[caseId].text += event.text;
      }
      updateLiveAnswer(caseId);
    }
  } catch (err) {
    error = err.message;
  } finally {
    delete state.chats[caseId];
    if (state.caseId === caseId) renderTabs();
    if (chatVisible(caseId)) await renderChat(findElement("#tab-content"), error);
    else if (error) toast(`Bielik: ${error}`, true);
    else toast("Bielik odpowiedział – zobacz zakładkę „Rozmowa z Bielikiem”");
  }
}

function watchServerAnswer(caseId) {

  setTimeout(async () => {
    if (!chatVisible(caseId) || state.chats[caseId]?.local) return;
    const data = await api(`/api/cases/${caseId}/chat`).catch(() => null);
    if (!data) return;
    if (data.pending) {
      state.chats[caseId] = { text: data.pending.text, status: data.pending.status, local: false };
      updateLiveAnswer(caseId);
      watchServerAnswer(caseId);
    } else {
      delete state.chats[caseId];
      renderTabs();
      renderChat(findElement("#tab-content"));
    }
  }, 1500);
}

async function setupPeriodBar(root, caseId) {
  const period = state.periods[caseId] ||= { from: "", to: "", auto: true };
  const fromInput = findElement("#period-from", root), toInput = findElement("#period-to", root), auto = findElement("#period-auto", root), info = findElement("#period-info", root);
  fromInput.value = period.from; toInput.value = period.to; auto.checked = period.auto;
  const describe = () => {
    const manual = period.from || period.to;
    info.textContent = manual
      ? `Wszystkie sprawdzenia tylko z okresu ${period.from || "początek"} – ${period.to || "koniec"}.`
      : period.auto ? "Cały zakres; data w pytaniu (np. „24 października”) zawęzi okres automatycznie." : "Cały zakres danych.";
    const label = findElement("#period-label", root);
    if (label) label.textContent = manual ? `${period.from || "początek"} – ${period.to || "koniec"}` : "Okres analizy";
    fromInput.max = toInput.value || fromInput.max; toInput.min = fromInput.value || toInput.min;
  };
  const save = () => { period.from = fromInput.value; period.to = toInput.value; period.auto = auto.checked; describe(); };
  fromInput.onchange = save; toInput.onchange = save; auto.onchange = save;
  findElement("#period-all", root).onclick = () => { fromInput.value = ""; toInput.value = ""; save(); };
  findElement("#period-day", root).onclick = () => { if (fromInput.value) { toInput.value = fromInput.value; save(); } else fromInput.focus(); };
  try {
    const span = await api(`/api/cases/${caseId}/range`);
    if (span.first) { fromInput.min = toInput.min = span.first; fromInput.max = toInput.max = span.last;
      fromInput.title = toInput.title = `Dane sprawy: ${span.first} – ${span.last}`; }
  } catch (error) {  }
  describe();
}

async function renderChat(root, error = null) {
  const caseId = state.caseId;
  const { history, pending } = await api(`/api/cases/${caseId}/chat`);
  if (state.tab !== "chat" || state.caseId !== caseId) return;
  if (pending && !state.chats[caseId]) state.chats[caseId] = { text: pending.text, status: pending.status, local: false };
  const busyNow = chatBusy(caseId);
  const ready = state.case.phones.filter((phone) => phone.status === "gotowe").length;
  root.innerHTML = `
    <div class="chat">
      <div class="chat-log" id="chat-log"></div>
      <div>
        <div class="period-bar" id="period-bar" ${state.periods[caseId]?.from || state.periods[caseId]?.to ? "" : "hidden"}>
          <label class="small">od <input type="date" id="period-from"></label>
          <label class="small">do <input type="date" id="period-to"></label>
          <button type="button" class="ghost small-btn" id="period-day" title="Ustaw „do” równe „od”">Jeden dzień</button>
          <button type="button" class="ghost small-btn" id="period-all">Cały zakres</button>
          <label class="small check"><input type="checkbox" id="period-auto"> rozpoznawaj datę z pytania</label>
          <span class="hint small" id="period-info"></span>
        </div>
        <form class="composer" id="chat-form">
          <textarea id="chat-input" rows="1" placeholder="Zadaj pytanie o sprawę…" aria-label="Pytanie o sprawę"></textarea>
          <div class="composer-bar">
            <button type="button" id="toggle-period" class="quiet" aria-expanded="false">${icon("calendar")}<span id="period-label">Okres analizy</span></button>
            <button type="button" id="clear-chat" class="quiet danger" ${busyNow ? "disabled" : ""}>${icon("trash")}<span>Wyczyść rozmowę</span></button>
            <span class="hint small composer-hint">Enter wysyła · Shift+Enter nowa linia</span>
            <button class="send" id="chat-send" title="Wyślij" aria-label="Wyślij" ${busyNow ? "disabled" : ""}>${icon("send")}</button>
          </div>
        </form>
      </div>
    </div>`;
  const log = findElement("#chat-log", root);
  const addMsg = (role, text) => {
    const element = document.createElement("div");
    element.className = `msg ${role}`;
    if (role === "assistant" && text) { element.innerHTML = answerHtml(text); wireAnswer(element, text); }
    else element.textContent = text;
    log.appendChild(element);
    return element;
  };
  if (!history.length && !busyNow) {
    log.innerHTML = `<div class="chat-empty"><h5>Zapytaj o sprawę</h5><p class="hint">Bielik odpowiada na podstawie wpisów znalezionych w bazie i podaje źródło każdego zdania.</p>
      <div class="examples">${CHAT_EXAMPLES.map((example) => `<button type="button" class="example">${escapeHtml(example)}</button>`).join("")}</div></div>`;
    log.querySelectorAll(".example").forEach((button) => { button.onclick = () => { findElement("#chat-input", root).value = button.textContent; findElement("#chat-form", root).requestSubmit(); }; });
  }
  history.forEach((message) => addMsg(message.role, message.content));
  if (busyNow) {
    addMsg("assistant thinking", "").id = "chat-live";
    updateLiveAnswer(caseId);
    if (!state.chats[caseId].local) watchServerAnswer(caseId);
  }
  if (error) addMsg("assistant", `Błąd: ${error}`);
  log.scrollTop = log.scrollHeight;

  const input = findElement("#chat-input", root);
  const grow = () => { input.style.height = "auto"; input.style.height = `${Math.min(input.scrollHeight + 2, 160)}px`; };
  input.oninput = grow;
  const toggle = findElement("#toggle-period", root), periodBar = findElement("#period-bar", root);
  const markToggle = () => { toggle.setAttribute("aria-expanded", String(!periodBar.hidden)); toggle.classList.toggle("on", !periodBar.hidden); };
  toggle.onclick = () => { periodBar.hidden = !periodBar.hidden; markToggle(); };
  markToggle();
  input.onkeydown = (event) => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); findElement("#chat-form", root).requestSubmit(); } };
  findElement("#chat-form", root).onsubmit = async (event) => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text || chatBusy(caseId)) return;
    input.value = "";
    grow();
    findElement(".chat-empty", log)?.remove();
    const send = findElement("#chat-send", root);
    send.disabled = true;
    findElement("#clear-chat", root).disabled = true;
    const questionElement = addMsg("user", text);
    const live = addMsg("assistant thinking", "Szukam w danych…");
    live.id = "chat-live";
    questionElement.scrollIntoView({ block: "nearest" });
    askBielik(caseId, text);
  };
  setupPeriodBar(root, caseId);
  findElement("#clear-chat", root).onclick = async () => {
    const confirmed = await modal({ title: "Wyczyścić rozmowę z Bielikiem?", confirm: "Wyczyść", danger: true,
      html: "<p>Cała historia pytań i odpowiedzi w tej sprawie zostanie usunięta. <b>Tego nie da się cofnąć.</b></p>" });
    if (!confirmed) return;
    await api(`/api/cases/${caseId}/chat`, { method: "DELETE" });
    toast("Wyczyszczono rozmowę");
    renderChat(root);
  };
}

(async () => {
  await loadCases();
  const link = new URLSearchParams(location.hash.slice(1));
  const saved = Number(link.get("sprawa") || localStorage.getItem("caseId"));
  if (saved && state.cases.some((caseItem) => caseItem.id === saved)) {
    if (link.get("podzakladka") && link.get("zakladka")?.startsWith("phone-")) state.phoneSub[Number(link.get("zakladka").slice(6))] = link.get("podzakladka");
    await openCase(saved, link.get("zakladka") || "phones");
    if (link.get("dodaj")) openAddPhone();
  }
})();


const BUTTON_VARIANTS = [["danger-solid", "btn-danger"], ["primary", "btn-primary"], ["ghost", "btn-outline-secondary"]];

function decorate(root) {
  root.querySelectorAll("button:not([data-styled])").forEach((button) => {
    button.dataset.styled = "1";
    if (button.closest(".tabs, .subtabs, .segments, #case-list") || button.matches(".new-case, .quiet, .send, .source-chip, .copy-answer, .example")) return;
    if (button.closest(".menu-list")) {
      button.classList.add("dropdown-item");
      if (button.classList.contains("danger")) button.classList.add("text-danger");
      return;
    }
    button.classList.add("btn");
    const variant = BUTTON_VARIANTS.find(([name]) => button.classList.contains(name));
    button.classList.add(variant ? variant[1] : "btn-outline-secondary");
    if (button.classList.contains("small-btn") || button.closest(".toolbar")) button.classList.add("btn-sm");
    if (button.classList.contains("wide")) button.classList.add("w-100");
  });
  root.querySelectorAll("input:not([data-styled]), select:not([data-styled]), textarea:not([data-styled])").forEach((field) => {
    field.dataset.styled = "1";
    if (field.type === "checkbox" || field.type === "radio") {
      field.classList.add("form-check-input", "m-0");
      const label = field.closest("label");
      if (label) label.classList.add("form-check", "form-switch", "d-inline-flex", "align-items-center", "gap-2", "ps-0", "mb-0");
      if (field.type === "checkbox") field.setAttribute("role", "switch");
    } else if (field.type === "file" || field.type === "hidden") {
      return;
    } else {
      field.classList.add(field.tagName === "SELECT" ? "form-select" : "form-control");
      if (field.closest(".toolbar, .list-toolbar, .period-bar, .thread-head, .composer")) field.classList.add(field.tagName === "SELECT" ? "form-select-sm" : "form-control-sm");
    }
  });
}

decorate(document.body);
new MutationObserver((mutations) => {
  for (const mutation of mutations) for (const node of mutation.addedNodes) if (node.nodeType === 1) decorate(node.parentElement || node);
}).observe(document.body, { childList: true, subtree: true });
