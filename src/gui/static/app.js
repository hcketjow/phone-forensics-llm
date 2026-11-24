"use strict";

// ---------- stan i pomocnicze

const state = { cases: [], caseId: null, case: null, tab: "phones", phoneSub: {}, conv: {}, poll: null,
  tables: {}, convOpts: {} };
const $ = (sel, root = document) => root.querySelector(sel);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtTime = (t) => (t ? esc(t.slice(0, 16)) : '<span class="hint">bez czasu</span>');
const statusClass = (s) => ({ "gotowe": "ok", "przetwarzanie": "busy", "w kolejce": "busy", "oczekuje": "busy", "błąd": "bad", "przerwane": "bad" }[s] || "");
const busy = (p) => ["przetwarzanie", "w kolejce", "oczekuje"].includes(p.status);

async function api(path, options = {}) {
  const opts = { ...options };
  if (opts.json !== undefined) {
    opts.body = JSON.stringify(opts.json);
    opts.headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
    delete opts.json;
  }
  const res = await fetch(path, opts);
  const data = res.headers.get("Content-Type")?.includes("json") ? await res.json() : await res.text();
  if (!res.ok) throw new Error(data?.error || data || res.statusText);
  return data;
}

function toast(message, isError = false) {
  const el = document.createElement("div");
  el.textContent = message;
  Object.assign(el.style, {
    position: "fixed", right: "18px", bottom: "18px", padding: "10px 14px", borderRadius: "10px", zIndex: 99,
    background: isError ? "var(--danger)" : "var(--accent)", color: "#fff", maxWidth: "420px", boxShadow: "0 4px 14px rgba(0,0,0,.2)",
  });
  document.body.appendChild(el);
  setTimeout(() => el.remove(), isError ? 7000 : 3500);
}

// Okno potwierdzenia / formularza. Zwraca obiekt z polami formularza po "OK" albo null po anulowaniu.
// Fokus startuje na "Anuluj", więc przypadkowy Enter niczego nie zatwierdza. requireText: trzeba
// przepisać podany tekst (np. nazwę sprawy), zanim przycisk zatwierdzenia się odblokuje.
function modal({ title, html = "", confirm = "OK", cancel = "Anuluj", danger = false, requireText = null, focusField = false }) {
  return new Promise((resolve) => {
    const dlg = $("#modal");
    dlg.innerHTML = `<form method="dialog" class="modal-form">
        <h3>${esc(title)}</h3><div class="modal-body">${html}</div>
        ${requireText ? `<label class="confirm-label">Aby potwierdzić, wpisz: <b>${esc(requireText)}</b><input class="confirm-text" autocomplete="off"></label>` : ""}
        <div class="row modal-actions">
          <button value="ok" class="ok ${danger ? "danger-solid" : "primary"}" ${requireText ? "disabled" : ""}>${esc(confirm)}</button>
          <button value="cancel" class="ghost cancel-btn" formnovalidate>${esc(cancel)}</button>
        </div></form>`;
    const ok = $(".ok", dlg), typed = $(".confirm-text", dlg);
    if (typed) typed.oninput = () => { ok.disabled = typed.value.trim() !== requireText.trim(); };
    dlg.returnValue = "";
    dlg.onclose = () => {
      if (dlg.returnValue !== "ok") return resolve(null);
      const values = {};
      dlg.querySelectorAll("[name]").forEach((el) => { values[el.name] = el.value; });
      resolve(values);
    };
    dlg.showModal();
    const first = focusField ? dlg.querySelector("[name]") : null;
    (first || typed || $(".cancel-btn", dlg)).focus();
  });
}

// Menu "Więcej ▾": otwiera się kliknięciem, zamyka kliknięciem poza nim.
function setupMenu(button) {
  const list = button.nextElementSibling;
  button.onclick = (e) => {
    e.stopPropagation();
    document.querySelectorAll(".menu-list").forEach((m) => { if (m !== list) m.hidden = true; });
    list.hidden = !list.hidden;
  };
  list.onclick = () => { list.hidden = true; };
}
document.addEventListener("click", () => document.querySelectorAll(".menu-list").forEach((m) => { m.hidden = true; }));

let uploading = 0;
window.addEventListener("beforeunload", (e) => { if (uploading) { e.preventDefault(); e.returnValue = ""; } });

const fileUrl = (phoneId, path) => `/api/phones/${phoneId}/file?path=${encodeURIComponent(path)}`;

// ---------- sprawy

async function loadCases() {
  state.cases = await api("/api/cases");
  const list = $("#case-list");
  list.innerHTML = state.cases.length ? "" : '<p class="hint small">Brak spraw.</p>';
  for (const c of state.cases) {
    const a = document.createElement("a");
    a.className = c.id === state.caseId ? "active" : "";
    a.innerHTML = `${esc(c.name)}<small>${c.phones} tel. · ${esc(c.created_at?.slice(0, 10))}</small>`;
    a.onclick = () => openCase(c.id);
    list.appendChild(a);
  }
}

async function openCase(id, tab = "phones") {
  state.caseId = id;
  state.tab = tab;
  localStorage.setItem("caseId", id);
  await refreshCase();
  await loadCases();
}

async function refreshCase(renderTab = true) {
  if (!state.caseId) return;
  try {
    state.case = await api(`/api/cases/${state.caseId}`);
  } catch (e) {
    state.caseId = null; state.case = null;
    $("#case").hidden = true; $("#welcome").hidden = false;
    return;
  }
  $("#welcome").hidden = true;
  $("#case").hidden = false;
  $("#case-title").textContent = state.case.name;
  $("#case-desc-view").textContent = state.case.description || "Brak opisu – kliknij „Edytuj sprawę”, aby go dodać.";
  $("#case-desc-view").classList.toggle("hint", !state.case.description);
  renderTabs();
  if (renderTab) renderTabContent();
  schedulePoll();
}

function schedulePoll() {
  clearTimeout(state.poll);
  if (state.case?.phones.some(busy)) {
    state.poll = setTimeout(async () => {
      const before = JSON.stringify(state.case.phones.map((p) => [p.id, p.status, p.stage]));
      await refreshCase(false);
      const after = JSON.stringify(state.case.phones.map((p) => [p.id, p.status, p.stage]));
      if (before !== after || state.tab === "phones" || String(state.tab).startsWith("phone-")) renderTabContent(true);
    }, 3000);
  }
}

function renderTabs() {
  const tabs = $("#tabs");
  tabs.innerHTML = "";
  const add = (key, label, html) => {
    const b = document.createElement("button");
    b.className = state.tab === key ? "active" : "";
    b.innerHTML = html || esc(label);
    b.onclick = () => { state.tab = key; renderTabs(); renderTabContent(); };
    tabs.appendChild(b);
  };
  add("phones", "Telefony");
  for (const p of state.case.phones) {
    add(`phone-${p.id}`, p.name, `<span class="dot ${statusClass(p.status)}"></span>${esc(p.name)}`);
  }
  add("links", "Powiązania");
  add("chat", "Rozmowa z Bielikiem", chatBusy(state.caseId)
    ? '<span class="dot busy pulse"></span>Rozmowa z Bielikiem · odpowiada…' : null);
  if (!["phones", "links", "chat"].includes(state.tab) && !state.case.phones.some((p) => `phone-${p.id}` === state.tab)) {
    state.tab = "phones";
  }
}

function renderTabContent(soft = false) {
  const root = $("#tab-content");
  if (state.tab === "phones") return renderPhones(root, soft);
  if (state.tab === "links") return soft ? null : renderLinks(root);
  if (state.tab === "chat") return soft ? null : renderChat(root);
  const phone = state.case.phones.find((p) => `phone-${p.id}` === state.tab);
  if (phone) return renderPhone(root, phone, soft);
}

$("#new-case").onclick = async () => {
  const res = await modal({
    title: "Nowa sprawa", confirm: "Utwórz sprawę", focusField: true,
    html: `<label>Nazwa sprawy<input name="name" value="Nowa sprawa" required></label>
           <label>Opis <span class="hint small">(opcjonalnie – Bielik dostanie go jako kontekst)</span><textarea name="description" rows="3"></textarea></label>`,
  });
  if (!res) return;
  const c = await api("/api/cases", { method: "POST", json: { name: res.name, description: res.description } });
  toast(`Utworzono sprawę „${c.name}”`);
  await openCase(c.id);
};

// Edycja sprawy: dopiero po kliknięciu "Edytuj", zapis przyciskiem "Zapisz" (nie w trakcie pisania).
const caseForm = $("#case-edit");
$("#edit-case").onclick = () => {
  caseForm.name.value = state.case.name;
  caseForm.description.value = state.case.description || "";
  caseForm.hidden = false;
  $(".case-view").hidden = true;
  $("#edit-case").hidden = true;
  caseForm.name.focus();
};
const closeCaseForm = () => { caseForm.hidden = true; $(".case-view").hidden = false; $("#edit-case").hidden = false; };
$(".cancel", caseForm).onclick = closeCaseForm;
caseForm.onsubmit = async (e) => {
  e.preventDefault();
  try {
    await api(`/api/cases/${state.caseId}`, { method: "PATCH", json: { name: caseForm.name.value, description: caseForm.description.value } });
    closeCaseForm();
    toast("Zapisano zmiany sprawy");
    await refreshCase(false);
    loadCases();
  } catch (err) { toast(err.message, true); }
};

setupMenu($("#case-more"));
$("#delete-case").onclick = async () => {
  const c = state.case;
  const res = await modal({
    title: "Usunąć sprawę?", confirm: "Usuń sprawę", danger: true, requireText: c.name,
    html: `<p>Sprawa <b>${esc(c.name)}</b> zniknie z GUI razem z listą telefonów (${c.phones.length}),
             ich oznaczeniami i notatkami oraz historią rozmowy z Bielikiem. <b>Tego nie da się cofnąć.</b></p>
           <p class="hint small">Bazy danych telefonów i ekstrakcje na dysku zostaną – można je dodać ponownie do innej sprawy.</p>`,
  });
  if (!res) return;
  await api(`/api/cases/${state.caseId}`, { method: "DELETE" });
  toast(`Usunięto sprawę „${c.name}”`);
  state.caseId = null; localStorage.removeItem("caseId");
  $("#case").hidden = true; $("#welcome").hidden = false;
  loadCases();
};

// ---------- zakładka Telefony

function renderPhones(root, soft) {
  if (!soft || !$("#dropzone", root)) {
    root.innerHTML = "";
    root.appendChild($("#tpl-phones").content.cloneNode(true));
    setupDropzone(root);
    loadDetected();
    $("#path-add").onclick = async () => {
      const path = $("#path-input").value.trim();
      if (!path) return;
      const isDb = path.toLowerCase().endsWith(".db");
      const ok = await modal({
        title: "Dodać telefon?", confirm: isDb ? "Dodaj" : "Dodaj i przetwórz",
        html: `<p>Ścieżka: <code>${esc(path)}</code></p>` + (isDb
          ? "<p>To gotowa baza – telefon będzie od razu dostępny, bez przetwarzania.</p>"
          : "<p>Ekstrakcja zostanie przetworzona w tle (ekstrakcja, zdjęcia, nagrania, tłumaczenie, agenci). Może to potrwać od kilkudziesięciu minut do kilku godzin.</p>"),
      });
      if (!ok) return;
      try {
        await api(`/api/cases/${state.caseId}/phones`, { method: "POST", json: { path } });
        $("#path-input").value = "";
        toast("Dodano telefon – przetwarzanie w tle");
        await refreshCase();
      } catch (e) { toast(e.message, true); }
    };
  }
  renderPhoneCards();
}

async function loadDetected() {
  const box = $("#detected");
  if (!box) return;
  try {
    const items = await api("/api/detected");
    const used = new Set(state.case.phones.map((p) => p.source_path));
    box.innerHTML = items.length ? "" : '<p class="hint small">Nie znaleziono ekstrakcji w folderze data/.</p>';
    for (const it of items) {
      const row = document.createElement("div");
      row.className = "detected-item";
      row.innerHTML = `<div><b>${esc(it.name)}</b><small>${esc(it.root)}</small></div>`;
      const btn = document.createElement("button");
      btn.textContent = used.has(it.path) ? "Dodany" : "Dodaj";
      btn.disabled = used.has(it.path);
      btn.onclick = async () => {
        const ok = await modal({
          title: `Dodać ${it.name}?`, confirm: "Dodaj i przetwórz",
          html: `<p>Folder: <code>${esc(it.root)}</code></p>
                 <p>Dane nie są kopiowane. Przetwarzanie (ekstrakcja, zdjęcia, nagrania, tłumaczenie, agenci) ruszy w tle
                   i może potrwać od kilkudziesięciu minut do kilku godzin.</p>`,
        });
        if (!ok) return;
        btn.disabled = true;
        try {
          await api(`/api/cases/${state.caseId}/phones`, { method: "POST", json: { path: it.path, name: it.name } });
          toast(`Dodano ${it.name} – przetwarzanie w tle`);
          await refreshCase();
        } catch (e) { toast(e.message, true); btn.disabled = false; }
      };
      row.appendChild(btn);
      box.appendChild(row);
    }
  } catch (e) { box.textContent = e.message; }
}

const statusText = (p) => `${p.status}${p.stage ? " · " + p.stage : ""}${p.error ? " – " + p.error : ""}`;

state.editing = new Set();   // telefony w trybie edycji – odświeżanie ich nie nadpisuje

function renderPhoneCards() {
  const box = $("#phone-cards");
  if (!box) return;
  // Ten sam zestaw telefonów: aktualizujemy tylko status (karty w edycji zostają nietknięte).
  const shown = [...box.querySelectorAll(".phone-card")].map((c) => c.dataset.id).join(",");
  if (shown && shown === state.case.phones.map((p) => String(p.id)).join(",")) {
    for (const p of state.case.phones) {
      const card = box.querySelector(`.phone-card[data-id="${p.id}"]`);
      if (card.dataset.status !== p.status && !state.editing.has(p.id)) { card.replaceWith(phoneCard(p)); continue; }
      $(".dot", card).className = `dot ${statusClass(p.status)}`;
      const line = $(".status-line", card);
      line.textContent = statusText(p);
      line.classList.toggle("error", p.status === "błąd");
    }
    return;
  }
  box.innerHTML = state.case.phones.length ? "" : '<p class="hint">Brak telefonów – dodaj pierwszą ekstrakcję powyżej.</p>';
  for (const p of state.case.phones) box.appendChild(phoneCard(p));
}

function phoneCard(p) {
  const card = document.createElement("div");
  card.className = `card phone-card rel-${p.relation}`;
  card.dataset.id = p.id;
  card.dataset.status = p.status;
  const canRestart = ["błąd", "przerwane"].includes(p.status) && p.extraction_root;
  const path = p.db_path || p.extraction_root || p.source_path || "";
  card.innerHTML = `
    <div class="head"><span class="dot ${statusClass(p.status)}"></span><b class="pname">${esc(p.name)}</b></div>
    <div class="status-line ${p.status === "błąd" ? "error" : ""}">${esc(statusText(p))}</div>
    <div class="view">
      <div class="field"><span class="label">Związek ze sprawą</span><span><span class="badge">${esc(p.relation_label)}</span></span></div>
      <div class="field"><span class="label">Notatka śledczego</span>
        <p class="note-view ${p.note ? "" : "empty-note"}">${esc(p.note || "brak notatki")}</p></div>
      <div class="row">
        <button class="open primary small-btn" ${p.status === "gotowe" ? "" : 'title="Dane będą dostępne po przetworzeniu – można podejrzeć log"'}>Otwórz</button>
        <button class="edit small-btn">✎ Edytuj</button>
        <div class="menu">
          <button class="more ghost small-btn" aria-haspopup="true">Więcej ▾</button>
          <div class="menu-list" hidden>
            ${canRestart ? '<button class="restart">Uruchom przetwarzanie ponownie…</button>' : ""}
            <button class="remove danger">Usuń ze sprawy…</button>
          </div>
        </div>
      </div>
    </div>
    <form class="card-edit" hidden>
      <span class="editing-badge">Edycja – zmiany zapiszą się dopiero po kliknięciu „Zapisz”</span>
      <label>Nazwa telefonu<input name="name" value="${esc(p.name)}" required></label>
      <label>Związek ze sprawą<select name="relation">${Object.entries(state.case.relations)
        .map(([k, v]) => `<option value="${k}" ${k === p.relation ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></label>
      <label>Notatka śledczego <span class="hint small">(Bielik ją zobaczy)</span>
        <textarea name="note" rows="3" placeholder="Np. dlaczego podejrzewamy powiązanie">${esc(p.note)}</textarea></label>
      <div class="row"><button class="primary small-btn" type="submit">Zapisz</button><button type="button" class="ghost small-btn cancel">Anuluj</button></div>
    </form>
    <div class="hint small" title="${esc(path)}">${esc(path)}</div>`;
  const view = $(".view", card), form = $(".card-edit", card);
  const setEditing = (on) => {
    view.hidden = on; form.hidden = !on;
    if (on) { state.editing.add(p.id); form.name.focus(); } else state.editing.delete(p.id);
  };
  $(".open", card).onclick = () => { state.tab = `phone-${p.id}`; renderTabs(); renderTabContent(); };
  $(".edit", card).onclick = () => setEditing(true);
  $(".cancel", form).onclick = () => { form.reset(); setEditing(false); };
  form.onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api(`/api/phones/${p.id}`, { method: "PATCH", json: { name: form.name.value, relation: form.relation.value, note: form.note.value } });
      state.editing.delete(p.id);
      toast(`Zapisano zmiany: ${form.name.value}`);
      await refreshCase(false);
      card.replaceWith(phoneCard(state.case.phones.find((x) => x.id === p.id)));
      renderTabs();
    } catch (err) { toast(err.message, true); }
  };
  setupMenu($(".more", card));
  const restart = $(".restart", card);
  if (restart) restart.onclick = async () => {
    const ok = await modal({ title: `Przetworzyć ${p.name} ponownie?`, confirm: "Uruchom ponownie",
      html: "<p>Pipeline ruszy od początku i utworzy nową bazę wyników. Może to potrwać od kilkudziesięciu minut do kilku godzin.</p>" });
    if (!ok) return;
    await api(`/api/phones/${p.id}/restart`, { method: "POST" });
    toast(`Uruchomiono ponownie: ${p.name}`);
    refreshCase();
  };
  $(".remove", card).onclick = async () => {
    const ok = await modal({
      title: "Usunąć telefon ze sprawy?", confirm: "Usuń ze sprawy", danger: true,
      html: `<p>Telefon <b>${esc(p.name)}</b> zniknie z tej sprawy razem z oznaczeniem związku i notatką.</p>
             <p class="hint small">Dane telefonu na dysku zostaną – można go dodać ponownie (gotową bazę bez ponownego przetwarzania).</p>`,
    });
    if (!ok) return;
    await api(`/api/phones/${p.id}`, { method: "DELETE" });
    toast(`Usunięto ${p.name} ze sprawy`);
    refreshCase();
  };
  return card;
}

// ---------- przeciąganie i przesyłanie

function setupDropzone(root) {
  const zone = $("#dropzone", root);
  zone.ondragover = (e) => { e.preventDefault(); zone.classList.add("over"); };
  zone.ondragleave = () => zone.classList.remove("over");
  zone.ondrop = async (e) => {
    e.preventDefault();
    zone.classList.remove("over");
    const entries = [...e.dataTransfer.items].map((i) => i.webkitGetAsEntry?.()).filter(Boolean);
    const groups = [];
    toast("Odczytywanie upuszczonych plików…");
    for (const entry of entries) {
      try {
        groups.push([entry.name, entry.isDirectory ? await readDirectory(entry, "") : [{ file: await entryFile(entry), path: entry.name }]]);
      } catch (err) { toast(`${entry.name}: ${err.message}`, true); }
    }
    await confirmAndUpload(groups);
  };
  $("#pick-folder", root).onclick = () => $("#folder-input", root).click();
  $("#pick-archive", root).onclick = () => $("#archive-input", root).click();
  $("#folder-input", root).onchange = async (e) => {
    const groups = {};
    for (const f of e.target.files) {
      const [top, ...rest] = f.webkitRelativePath.split("/");
      (groups[top] ||= []).push({ file: f, path: rest.join("/") });
    }
    e.target.value = "";
    await confirmAndUpload(Object.entries(groups));
  };
  $("#archive-input", root).onchange = async (e) => {
    const groups = [...e.target.files].map((f) => [f.name, [{ file: f, path: f.name }]]);
    e.target.value = "";
    await confirmAndUpload(groups);
  };
}

const entryFile = (entry) => new Promise((ok, fail) => entry.file(ok, fail));

async function readDirectory(dirEntry, prefix) {
  const reader = dirEntry.createReader();
  const out = [];
  for (;;) {
    const batch = await new Promise((ok, fail) => reader.readEntries(ok, fail));
    if (!batch.length) break;
    for (const entry of batch) {
      const path = prefix ? `${prefix}/${entry.name}` : entry.name;
      if (entry.isDirectory) out.push(...(await readDirectory(entry, path)));
      else out.push({ file: await entryFile(entry), path });
    }
  }
  return out;
}

const gb = (bytes) => `${(bytes / 1e9).toFixed(2)} GB`;

async function confirmAndUpload(groups) {
  groups = groups.filter(([, files]) => files.length);
  if (!groups.length) return;
  const rows = groups.map(([name, files]) => `<li><b>${esc(name)}</b> – ${files.length} plików, ${gb(files.reduce((n, f) => n + f.file.size, 0))}</li>`).join("");
  const ok = await modal({
    title: groups.length > 1 ? `Dodać ${groups.length} telefony?` : "Dodać telefon?", confirm: "Prześlij i przetwórz",
    html: `<ul>${rows}</ul>
           <p>Dane zostaną skopiowane do <code>data/extractions/</code>, a potem przetworzone w tle. Nie zamykaj karty
             do końca przesyłania. Jeśli ekstrakcja leży już na tym komputerze, szybciej będzie dodać ją ze ścieżki.</p>`,
  });
  if (!ok) return;
  for (const [name, files] of groups) await uploadPhone(name, files).catch((err) => toast(`${name}: ${err.message}`, true));
}

async function uploadPhone(name, files) {
  if (!files.length) throw new Error("pusty folder");
  const bar = $("#upload-progress"), fill = bar?.querySelector("div"), label = bar?.querySelector("span");
  const total = files.reduce((s, f) => s + f.file.size, 0);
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
  toast(`Przesłano ${name} – przetwarzanie w tle`);
  await refreshCase();
}

// ---------- zakładka telefonu

const PHONE_SUBTABS = [["conversations", "Konwersacje"], ["calls", "Połączenia"], ["persons", "Osoby"],
  ["locations", "Lokalizacje"], ["recordings", "Nagrania"], ["log", "Log przetwarzania"]];

function renderPhone(root, phone, soft) {
  const ready = phone.status === "gotowe" && phone.db_path;
  const sub = state.phoneSub[phone.id] || (ready ? "conversations" : "log");
  if (soft && !(sub === "log" || !ready)) return;    // dane gotowe – nie odświeżamy w trakcie przeglądania
  state.phoneSub[phone.id] = sub;
  root.innerHTML = `
    <div class="row" style="justify-content:space-between;margin-bottom:10px">
      <div><b>${esc(phone.name)}</b> <span class="badge">${esc(phone.relation_label)}</span>
        <span class="hint small"> · ${esc(phone.status)}${phone.stage ? " · " + esc(phone.stage) : ""}</span></div>
      <div id="overview" class="hint small"></div>
    </div>
    <div class="subtabs">${PHONE_SUBTABS.map(([k, l]) => `<button data-k="${k}" class="${k === sub ? "active" : ""}" ${!ready && k !== "log" ? "disabled" : ""}>${l}</button>`).join("")}</div>
    <div id="phone-body"></div>`;
  root.querySelectorAll(".subtabs button").forEach((b) => {
    b.onclick = () => { state.phoneSub[phone.id] = b.dataset.k; renderPhone(root, phone, false); };
  });
  const body = $("#phone-body", root);
  if (ready) {
    api(`/api/phones/${phone.id}/overview`).then((o) => {
      $("#overview", root).textContent = `${o.messages} wiadomości · ${o.calls} połączeń · ${o.agent_osoby} osób · ${o.agent_lokalizacje} miejsc · ${o.transcriptions} nagrań`;
    }).catch(() => {});
  }
  ({ conversations: viewConversations, calls: viewCalls, persons: viewPersons, locations: viewLocations,
     recordings: viewRecordings, log: viewLog })[sub](body, phone);
}

async function viewLog(body, phone) {
  const data = await api(`/api/phones/${phone.id}/log`);
  body.innerHTML = `${data.error ? `<p class="status-line error">${esc(data.error)}</p>` : ""}
    <pre class="log">${esc(data.log || "Log pojawi się po rozpoczęciu przetwarzania.")}</pre>`;
  const pre = $("pre", body);
  pre.scrollTop = pre.scrollHeight;
}

const CONV_SORTS = {
  newest: ["Najnowsze", (a, b) => cmpNullLast(b.last, a.last)],
  oldest: ["Najstarsze", (a, b) => cmpNullLast(a.first, b.first)],
  count: ["Najwięcej wiadomości", (a, b) => b.count - a.count],
  name: ["Nazwa A–Z", (a, b) => cmpNullLast(a.name || a.contact, b.name || b.contact)],
};

async function viewConversations(body, phone) {
  const convs = await api(`/api/phones/${phone.id}/conversations`);
  const opts = state.convOpts[phone.id] ||= { q: "", sort: "newest", source: "" };
  const sources = [...new Set(convs.map((c) => c.source).filter(Boolean))].sort();
  body.innerHTML = `<div class="split"><div class="list">
      <div class="toolbar list-toolbar">
        <input class="filter" placeholder="Szukaj rozmowy…" value="${esc(opts.q)}">
        <select class="sort">${Object.entries(CONV_SORTS).map(([k, [l]]) => `<option value="${k}" ${k === opts.sort ? "selected" : ""}>${l}</option>`).join("")}</select>
        <select class="source"><option value="">wszystkie aplikacje</option>${sources.map((v) => `<option ${v === opts.source ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>
        <span class="count hint small"></span>
      </div><div class="items"></div></div>
    <div class="thread"><p class="hint">Wybierz rozmowę z listy.</p></div></div>`;
  const items = $(".items", body), thread = $(".thread", body), count = $(".count", body);
  const draw = () => {
    items.innerHTML = "";
    const words = opts.q.toLowerCase().split(/\s+/).filter(Boolean);
    const shown = convs
      .filter((c) => !opts.source || c.source === opts.source)
      .filter((c) => words.every((w) => `${c.name || ""} ${c.contact} ${c.source} ${c.preview}`.toLowerCase().includes(w)))
      .sort(CONV_SORTS[opts.sort][1]);
    count.textContent = `${shown.length} z ${convs.length}`;
    for (const c of shown) {
      const el = document.createElement("div");
      const key = `${c.source}|${c.contact}`;
      el.className = `conv ${state.conv[phone.id] === key ? "active" : ""}`;
      el.innerHTML = `<b>${esc(c.name || c.contact || "(bez kontaktu)")}</b><small>${esc(c.source)} · ${c.count} wiad. · ${esc(c.last?.slice(0, 16) || "")}</small><small>${esc(c.preview)}</small>`;
      el.onclick = () => { state.conv[phone.id] = key; draw(); openThread(thread, phone, c); };
      items.appendChild(el);
    }
    if (!shown.length) items.innerHTML = '<p class="hint small" style="padding:10px">Brak rozmów.</p>';
  };
  $(".filter", body).oninput = (e) => { opts.q = e.target.value; draw(); };
  $(".sort", body).onchange = (e) => { opts.sort = e.target.value; draw(); };
  $(".source", body).onchange = (e) => { opts.source = e.target.value; draw(); };
  draw();
  const current = convs.find((c) => `${c.source}|${c.contact}` === state.conv[phone.id]);
  if (current) openThread(thread, phone, current);
}

function highlight(html, words) {
  if (!words.length) return html;
  const pattern = new RegExp(`(${words.map((w) => esc(w).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "gi");
  // podświetlenie tylko w tekście, nie w znacznikach HTML
  return html.split(/(<[^>]+>)/).map((part) => (part.startsWith("<") ? part : part.replace(pattern, "<mark>$1</mark>"))).join("");
}

async function openThread(thread, phone, conv) {
  thread.innerHTML = '<p class="hint">Wczytywanie…</p>';
  const msgs = await api(`/api/phones/${phone.id}/messages?source=${encodeURIComponent(conv.source)}&contact=${encodeURIComponent(conv.contact)}`);
  thread.innerHTML = `<div class="thread-head">
      <span class="hint small">${esc(conv.source)} · ${esc(conv.name || "")} ${esc(conv.contact)}</span>
      <span class="row"><input class="thread-search" placeholder="Szukaj w rozmowie…">
        <select class="thread-dir"><option value="">wszystkie</option><option value="sent">wysłane</option><option value="received">odebrane</option></select>
        <span class="count hint small"></span></span>
    </div><div class="bubbles"></div>`;
  const box = $(".bubbles", thread), count = $(".count", thread);
  const draw = () => {
    const words = $(".thread-search", thread).value.toLowerCase().split(/\s+/).filter(Boolean);
    const dir = $(".thread-dir", thread).value;
    box.innerHTML = "";
    let shown = 0;
    for (const m of msgs) {
      const haystack = `${m.body || ""} ${m.translated_text || ""} ${m.transcription || ""} ${m.transcription_translated || ""}`.toLowerCase();
      if (dir && (dir === "sent") !== (m.direction === "sent")) continue;
      if (words.length && !words.every((w) => haystack.includes(w))) continue;
      shown += 1;
      const el = document.createElement("div");
      el.className = `bubble ${m.direction === "sent" ? "sent" : ""}`;
      el.innerHTML = highlight(bubbleHtml(phone, m), words);
      box.appendChild(el);
    }
    count.textContent = `${shown} z ${msgs.length}`;
    if (!shown) box.innerHTML = '<p class="hint">Brak wiadomości dla tego filtru.</p>';
  };
  $(".thread-search", thread).oninput = draw;
  $(".thread-dir", thread).onchange = draw;
  draw();
  thread.scrollTop = thread.scrollHeight;
}

function bubbleHtml(phone, m) {
  let html = esc(m.body || "");
  if (m.translated_text && m.translated_text !== m.body) html += `<div class="tr">PL: ${esc(m.translated_text)}</div>`;
  const local = m.attachment_in_extraction;
  if (local) {
    const url = fileUrl(phone.id, local);
    if ((m.type || "").startsWith("image/")) html += `<a href="${url}" target="_blank"><img src="${url}" alt="załącznik" loading="lazy"></a>`;
    else if ((m.type || "").startsWith("audio/")) html += `<audio controls preload="none" src="${url}"></audio>`;
    else html += `<div><a href="${url}" target="_blank">📎 ${esc(local.split("/").pop())}</a></div>`;
  } else if (m.attachment) {
    html += `<div class="hint small">📎 ${esc(m.attachment.split("/").pop())} (brak pliku w ekstrakcji)</div>`;
  }
  if (m.transcription) html += `<div class="tr">🎙 ${esc(m.transcription)}${m.transcription_translated && m.transcription_translated !== m.transcription ? `<br>PL: ${esc(m.transcription_translated)}` : ""}</div>`;
  const status = [m.notes, m.read_utc ? `odczytano ${m.read_utc.slice(0, 16)}` : null].filter(Boolean).join(" · ");
  html += `<div class="meta">${fmtTime(m.time_utc)} UTC${status ? " · " + esc(status) : ""}</div>`;
  return html;
}

// Wspólna tabela: wyszukiwanie po wszystkich kolumnach, filtry z listy wartości, sortowanie kliknięciem
// w nagłówek (ponowne kliknięcie odwraca kolejność; puste wartości zawsze na końcu). Ustawienia są
// pamiętane per tabela, więc po powrocie do zakładki zostają.
function cmpNullLast(a, b) {
  const ea = a === null || a === undefined || a === "", eb = b === null || b === undefined || b === "";
  if (ea || eb) return ea && eb ? 0 : ea ? 1 : -1;
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b), "pl", { numeric: true, sensitivity: "base" });
}

const RELIABILITY_RANK = { wysoka: 0, "średnia": 1, niska: 2 };
const MAX_TABLE_ROWS = 2000;

function dataTable(body, key, { columns, rows, empty = "Brak danych.", filters = [], defaultSort = null }) {
  if (!rows.length) { body.innerHTML = `<p class="hint">${empty}</p>`; return; }
  const st = state.tables[key] ||= { q: "", sort: defaultSort ? defaultSort[0] : null, dir: defaultSort ? defaultSort[1] : 1, f: {} };
  const selects = filters.map((f, i) => {
    const values = [...new Set(rows.map(f.value).filter((v) => v !== null && v !== undefined && v !== ""))]
      .sort((x, y) => cmpNullLast(f.order ? f.order(x) : x, f.order ? f.order(y) : y));
    return `<label class="small hint">${esc(f.label)}
      <select data-f="${i}"><option value="">wszystkie</option>${values.map((v) => `<option ${st.f[i] === String(v) ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></label>`;
  }).join("");
  body.innerHTML = `<div class="toolbar"><input class="search" placeholder="Szukaj w tabeli…" value="${esc(st.q)}">${selects}
      <button class="ghost small-btn reset">Wyczyść filtry</button><span class="count hint small"></span></div>
    <div class="table-wrap"><table><thead><tr>${columns.map((c, i) =>
      `<th data-i="${i}" class="${c.sort ? "sortable" : ""}" title="${c.sort ? "Kliknij, aby sortować" : ""}">${esc(c.label)}<span class="arrow"></span></th>`).join("")}</tr></thead>
    <tbody></tbody></table></div>`;
  const tbody = $("tbody", body), count = $(".count", body);
  const searchText = rows.map((r) => columns.map((c) => String((c.text || c.sort || (() => ""))(r) ?? "")).join(" ").toLowerCase());
  const draw = () => {
    const words = st.q.toLowerCase().split(/\s+/).filter(Boolean);
    const idx = rows.map((_, i) => i).filter((i) => words.every((w) => searchText[i].includes(w))
      && filters.every((f, fi) => !st.f[fi] || String(f.value(rows[i]) ?? "") === st.f[fi]));
    if (st.sort !== null && columns[st.sort]?.sort) {
      const get = columns[st.sort].sort;
      idx.sort((x, y) => {
        const a = get(rows[x]), b = get(rows[y]);
        const ea = a === null || a === undefined || a === "", eb = b === null || b === undefined || b === "";
        if (ea || eb) return ea && eb ? 0 : ea ? 1 : -1;      // puste na końcu w obu kierunkach
        return cmpNullLast(a, b) * st.dir;
      });
    }
    tbody.innerHTML = idx.slice(0, MAX_TABLE_ROWS).map((i) => `<tr>${columns.map((c) => `<td>${c.html(rows[i]) ?? ""}</td>`).join("")}</tr>`).join("")
      || `<tr><td colspan="${columns.length}" class="hint">Brak wierszy dla tego filtru.</td></tr>`;
    count.textContent = `${idx.length} z ${rows.length}${idx.length > MAX_TABLE_ROWS ? ` (pokazano ${MAX_TABLE_ROWS})` : ""}`;
    body.querySelectorAll("th").forEach((th) => {
      $(".arrow", th).textContent = Number(th.dataset.i) === st.sort ? (st.dir > 0 ? " ▲" : " ▼") : "";
    });
  };
  $(".search", body).oninput = (e) => { st.q = e.target.value; draw(); };
  body.querySelectorAll("select[data-f]").forEach((sel) => { sel.onchange = () => { st.f[sel.dataset.f] = sel.value; draw(); }; });
  body.querySelectorAll("th.sortable").forEach((th) => {
    th.onclick = () => { const i = Number(th.dataset.i); st.dir = st.sort === i ? -st.dir : 1; st.sort = i; draw(); };
  });
  $(".reset", body).onclick = () => {
    st.q = ""; st.f = {}; $(".search", body).value = "";
    body.querySelectorAll("select[data-f]").forEach((sel) => { sel.value = ""; });
    draw();
  };
  draw();
}

const badge = (r) => (r ? `<span class="badge ${esc(r)}">${esc(r)}</span>` : "");
const DIRECTIONS = { sent: "wysłana", received: "odebrana", incoming: "przychodzące", outgoing: "wychodzące",
  missed: "nieodebrane", rejected: "odrzucone", blocked: "zablokowane", other: "inne" };
const dirLabel = (d) => DIRECTIONS[d] || d || "";

async function viewCalls(body, phone) {
  const calls = await api(`/api/phones/${phone.id}/calls`);
  dataTable(body, `calls-${phone.id}`, {
    rows: calls, empty: "Brak połączeń.", defaultSort: [0, -1],
    columns: [
      { label: "Czas (UTC)", sort: (c) => c.time_utc, html: (c) => fmtTime(c.time_utc) },
      { label: "Kierunek", sort: (c) => dirLabel(c.direction), html: (c) => esc(dirLabel(c.direction)) },
      { label: "Numer", sort: (c) => c.number, html: (c) => `<span class="num">${esc(c.number)}</span>` },
      { label: "Kontakt", sort: (c) => c.contact_name, html: (c) => esc(c.contact_name) },
      { label: "Czas trwania", sort: (c) => c.duration_s, html: (c) => (c.duration_s != null ? `${c.duration_s} s` : "") },
    ],
    filters: [{ label: "Kierunek", value: (c) => dirLabel(c.direction) }, { label: "Kontakt", value: (c) => c.contact_name || c.number }],
  });
}

async function viewPersons(body, phone) {
  const persons = await api(`/api/phones/${phone.id}/persons`);
  const kind = (p) => [p.phone && "telefon", p.email && "e-mail", p.handle && "login/JID", p.name && !p.phone && !p.email && !p.handle && "tylko imię"].filter(Boolean).join(", ");
  dataTable(body, `persons-${phone.id}`, {
    rows: persons, empty: "Brak osób – agent osób mógł nie zostać uruchomiony.", defaultSort: [5, -1],
    columns: [
      { label: "Imię / nazwa", sort: (p) => p.name, html: (p) => esc(p.name) },
      { label: "Telefon", sort: (p) => p.phone, html: (p) => `<span class="num">${esc(p.phone)}</span>` },
      { label: "E-mail", sort: (p) => p.email, html: (p) => esc(p.email) },
      { label: "Login / JID", sort: (p) => p.handle, html: (p) => esc(p.handle) },
      { label: "Wiarygodność", sort: (p) => RELIABILITY_RANK[p.reliability], text: (p) => p.reliability, html: (p) => badge(p.reliability) },
      { label: "Źródła", sort: (p) => p.sources.length, text: (p) => p.sources.join(" "),
        html: (p) => `<span class="small" title="${esc(p.sources.join("\n"))}">${p.sources.length} · ${esc(p.sources[0] || "")}</span>` },
    ],
    filters: [{ label: "Wiarygodność", value: (p) => p.reliability, order: (v) => RELIABILITY_RANK[v] },
      { label: "Rodzaj danych", value: kind }, { label: "Źródło", value: (p) => p.sources[0] }],
  });
}

async function viewLocations(body, phone) {
  const locs = await api(`/api/phones/${phone.id}/locations`);
  const found = { tabela: "tabela aplikacji", tekst: "wzmianka w tekście", artefakt: "plik binarny (dekoder)", locations: "locations" };
  dataTable(body, `locations-${phone.id}`, {
    rows: locs, empty: "Brak lokalizacji.",
    columns: [
      { label: "Czas (UTC)", sort: (l) => l.time_utc, html: (l) => fmtTime(l.time_utc) },
      { label: "Miejsce", sort: (l) => l.place || l.address, html: (l) => esc(l.place || l.address || "") },
      { label: "Współrzędne", sort: (l) => l.latitude, text: (l) => (l.latitude != null ? `${l.latitude} ${l.longitude}` : ""),
        html: (l) => (l.latitude != null ? `<span class="num">${l.latitude.toFixed(5)}, ${l.longitude.toFixed(5)}</span>` : "") },
      { label: "Wiarygodność", sort: (l) => RELIABILITY_RANK[l.reliability], text: (l) => l.reliability, html: (l) => badge(l.reliability) },
      { label: "Skąd", sort: (l) => found[l.found_by] || l.found_by, text: (l) => `${found[l.found_by] || l.found_by} ${l.source}`,
        html: (l) => `<span class="small">${esc(found[l.found_by] || l.found_by)} · ${esc(l.source || "")}</span>` },
      { label: "Cytat / uzasadnienie", text: (l) => l.quote || l.reason || l.category,
        html: (l) => `<span class="small">${esc(l.quote || l.reason || l.category || "")}</span>` },
    ],
    filters: [{ label: "Wiarygodność", value: (l) => l.reliability, order: (v) => RELIABILITY_RANK[v] },
      { label: "Skąd", value: (l) => found[l.found_by] || l.found_by },
      { label: "Ze współrzędnymi", value: (l) => (l.latitude != null ? "tak" : "nie") }],
  });
}

async function viewRecordings(body, phone) {
  const recs = await api(`/api/phones/${phone.id}/recordings`);
  dataTable(body, `recordings-${phone.id}`, {
    rows: recs, empty: "Brak nagrań.", defaultSort: [0, 1],
    columns: [
      { label: "Czas (UTC)", sort: (r) => r.time_utc, html: (r) => fmtTime(r.time_utc) },
      { label: "Aplikacja", sort: (r) => r.app, html: (r) => esc(r.app) },
      { label: "Nagranie", sort: (r) => r.name, html: (r) => `${esc(r.name)}${r.path ? `<br><audio controls preload="none" src="${fileUrl(phone.id, r.path)}"></audio>` : ""}` },
      { label: "Długość", sort: (r) => r.duration_s, html: (r) => (r.duration_s != null ? `${r.duration_s} s` : "") },
      { label: "Transkrypcja", text: (r) => r.text || r.error, html: (r) => esc(r.text || r.error || "") },
      { label: "Tłumaczenie", text: (r) => r.translated_text, html: (r) => esc(r.translated_text || "") },
    ],
    filters: [{ label: "Aplikacja", value: (r) => r.app }, { label: "Język", value: (r) => r.language }],
  });
}

// ---------- powiązania

async function renderLinks(root) {
  root.innerHTML = '<p class="hint">Liczenie powiązań…</p>';
  const data = await api(`/api/cases/${state.caseId}/links`);
  const ids = data.shared_identifiers, places = data.shared_places;
  const ready = state.case.phones.filter((p) => p.status === "gotowe").length;
  const relation = Object.fromEntries(state.case.phones.map((p) => [p.name, p.relation_label]));
  root.innerHTML = `
    <div class="warn-box">Powiązania wyliczone automatycznie z danych (bez modelu). Telefony oznaczone jako
      „możliwe podejrzenie” traktuj jako hipotezę – wspólny kontakt nie oznacza jeszcze związku ze sprawą.</div>
    <h2>Wspólne numery i identyfikatory</h2><div id="l-ids"></div>
    <h2>Wspólne miejsca</h2><div id="l-places"></div>`;
  const empty = ready < 2 ? "Dodaj co najmniej dwa przetworzone telefony." : null;
  const total = (s, k) => s.phones.reduce((n, p) => n + p[k], 0);
  dataTable($("#l-ids", root), `links-ids-${state.caseId}`, {
    rows: ids, empty: empty || "Brak wspólnych numerów.", defaultSort: [3, -1],
    columns: [
      { label: "Numer (ostatnie 9 cyfr)", sort: (s) => s.key, text: (s) => `${s.key} ${s.raw.join(" ")}`,
        html: (s) => `<span class="num">…${esc(s.key)}</span><br><span class="hint small">${esc(s.raw.join(", "))}</span>` },
      { label: "Nazwy", sort: (s) => s.labels[0], text: (s) => s.labels.join(" "), html: (s) => esc(s.labels.join(", ")) },
      { label: "Telefony", sort: (s) => s.phones.length, text: (s) => s.phones.map((p) => p.phone).join(" "),
        html: (s) => s.phones.map((p) => `<b>${esc(p.phone)}</b>: ${p.messages} wiad., ${p.calls} poł.${p.in_contacts ? ", w kontaktach" : ""}`).join("<br>") },
      { label: "Wiadomości + połączenia", sort: (s) => total(s, "messages") + total(s, "calls"),
        html: (s) => `${total(s, "messages")} wiad. · ${total(s, "calls")} poł.` },
    ],
    filters: [{ label: "Telefon", value: (s) => (s.phones.length > 2 ? "3+ telefony" : s.phones.map((p) => p.phone).sort().join(" + ")) },
      { label: "W kontaktach", value: (s) => (s.phones.some((p) => p.in_contacts) ? "tak" : "nie") }],
  });
  dataTable($("#l-places", root), `links-places-${state.caseId}`, {
    rows: places, empty: empty || "Brak wspólnych miejsc.", defaultSort: [2, 1],
    columns: [
      { label: "Telefon A", sort: (s) => s.a.time_utc, text: (s) => `${s.phone_a} ${s.a.place} ${s.a.reliability}`,
        html: (s) => `<b>${esc(s.phone_a)}</b>: ${esc(s.a.place || "pozycja")}<br><span class="hint small">${esc(s.a.time_utc || "bez czasu")} · ${badge(s.a.reliability)}</span>` },
      { label: "Telefon B", sort: (s) => s.b.time_utc, text: (s) => `${s.phone_b} ${s.b.place} ${s.b.reliability}`,
        html: (s) => `<b>${esc(s.phone_b)}</b>: ${esc(s.b.place || "pozycja")}<br><span class="hint small">${esc(s.b.time_utc || "bez czasu")} · ${badge(s.b.reliability)}</span>` },
      { label: "Zgodność", sort: (s) => (s.same_name ? -1 : s.distance_km), text: (s) => (s.same_name ? "ta sama nazwa" : `${s.distance_km} km`),
        html: (s) => (s.same_name ? "ta sama nazwa" : `${s.distance_km} km od siebie`) },
    ],
    filters: [{ label: "Zgodność", value: (s) => (s.same_name ? "ta sama nazwa" : "bliska odległość") },
      { label: "Wiarygodność (najsłabsza)", value: (s) => [s.a.reliability, s.b.reliability].sort((x, y) => RELIABILITY_RANK[y] - RELIABILITY_RANK[x])[0],
        order: (v) => RELIABILITY_RANK[v] },
      { label: "Związek telefonu B", value: (s) => relation[s.phone_b] }],
  });
}

// ---------- rozmowa z Bielikiem

// Odpowiedź w toku jest trzymana w state.chats niezależnie od zakładek: strumień z serwera aktualizuje
// stan, a widok (jeśli akurat jest otwarty) tylko go wyświetla. Po przejściu do innej zakładki i powrocie
// widać więc "Bielik analizuje…" albo dotychczasowy tekst. Gdy strumienia w tej karcie nie ma (np. po
// odświeżeniu strony), stan odpowiedzi w toku pobierany jest z serwera co 1,5 s.
state.chats = {};      // caseId -> { text, local }
const chatBusy = (caseId) => Boolean(state.chats[caseId]);
const chatVisible = (caseId) => state.tab === "chat" && state.caseId === caseId && $("#chat-log");

function updateLiveAnswer(caseId) {
  if (!chatVisible(caseId)) return;
  const el = $("#chat-live"), log = $("#chat-log");
  if (!el) return;
  const chat = state.chats[caseId] || {};
  const text = chat.text || "";
  el.className = `msg assistant ${text ? "" : "thinking"}`;
  el.textContent = text || chat.status || "Bielik analizuje dane…";
  log.scrollTop = log.scrollHeight;
}

async function askBielik(caseId, question) {
  state.chats[caseId] = { text: "", status: "", local: true };
  renderTabs();
  let error = null;
  try {
    const res = await fetch(`/api/cases/${caseId}/chat`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message: question }),
    });
    if (!res.ok) throw new Error((await res.json()).error);
    // Strumień linii JSON: {"status": "..."} – postęp (przeszukiwanie), {"text": "..."} – kawałek odpowiedzi.
    const reader = res.body.getReader(), decoder = new TextDecoder();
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
    if (chatVisible(caseId)) await renderChat($("#tab-content"), error);
    else if (error) toast(`Bielik: ${error}`, true);
    else toast("Bielik odpowiedział – zobacz zakładkę „Rozmowa z Bielikiem”");
  }
}

function watchServerAnswer(caseId) {
  // odpowiedź w toku rozpoczęta w innej karcie / przed odświeżeniem strony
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
      renderChat($("#tab-content"));
    }
  }, 1500);
}

async function renderChat(root, error = null) {
  const caseId = state.caseId;
  const { history, pending } = await api(`/api/cases/${caseId}/chat`);
  if (state.tab !== "chat" || state.caseId !== caseId) return;   // użytkownik zdążył przejść gdzie indziej
  if (pending && !state.chats[caseId]) state.chats[caseId] = { text: pending.text, status: pending.status, local: false };
  const busyNow = chatBusy(caseId);
  const ready = state.case.phones.filter((p) => p.status === "gotowe").length;
  root.innerHTML = `
    <div class="chat">
      <div class="chat-log" id="chat-log"></div>
      <div>
        <div class="chat-tools">
          <span class="hint small">Bielik widzi: opis sprawy, ${ready}/${state.case.phones.length} przetworzonych telefonów z oznaczeniem związku,
            wyliczone powiązania oraz teksty wskazane przy przeszukaniu wszystkich wiadomości i nagrań (przed każdą odpowiedzią,
            zwykle 1–2 min). Odpowiedzi to pomoc, nie ustalenia.</span>
          <span class="row"><button id="show-context" class="ghost small-btn">Pokaż fakty dla modelu</button>
            <button id="clear-chat" class="ghost danger small-btn" ${busyNow ? "disabled" : ""}>Wyczyść rozmowę</button></span>
        </div>
        <details class="context" id="context-box" hidden><summary>Fakty przekazane modelowi</summary><pre class="log"></pre></details>
        <form class="chat-form" id="chat-form">
          <textarea id="chat-input" rows="3" placeholder="Np. Czy telefony A16 i A22 mają wspólne kontakty? Kto z kim się kontaktował 24 października?"></textarea>
          <button class="primary" id="chat-send" ${busyNow ? "disabled" : ""}>${busyNow ? "Bielik odpowiada…" : "Wyślij"}</button>
        </form>
      </div>
    </div>`;
  const log = $("#chat-log", root);
  const addMsg = (role, text) => {
    const el = document.createElement("div");
    el.className = `msg ${role}`;
    el.textContent = text;
    log.appendChild(el);
    return el;
  };
  if (!history.length && !busyNow) addMsg("assistant", "Zadaj pytanie o sprawę, np. o powiązania między telefonami, wspólne kontakty, miejsca albo treść rozmów.");
  history.forEach((m) => addMsg(m.role, m.content));
  if (busyNow) {
    addMsg("assistant thinking", "").id = "chat-live";   // pytanie jest już w historii (serwer zapisuje je od razu)
    updateLiveAnswer(caseId);
    if (!state.chats[caseId].local) watchServerAnswer(caseId);
  }
  if (error) addMsg("assistant", `Błąd: ${error}`);
  log.scrollTop = log.scrollHeight;

  const input = $("#chat-input", root);
  input.onkeydown = (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("#chat-form", root).requestSubmit(); } };
  $("#chat-form", root).onsubmit = async (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text || chatBusy(caseId)) return;
    input.value = "";
    const send = $("#chat-send", root);
    send.disabled = true; send.textContent = "Bielik odpowiada…";
    $("#clear-chat", root).disabled = true;
    const q = addMsg("user", text);
    const live = addMsg("assistant thinking", "Bielik analizuje dane…");
    live.id = "chat-live";
    q.scrollIntoView({ block: "nearest" });
    askBielik(caseId, text);
  };
  $("#clear-chat", root).onclick = async () => {
    const ok = await modal({ title: "Wyczyścić rozmowę z Bielikiem?", confirm: "Wyczyść", danger: true,
      html: "<p>Cała historia pytań i odpowiedzi w tej sprawie zostanie usunięta. <b>Tego nie da się cofnąć.</b></p>" });
    if (!ok) return;
    await api(`/api/cases/${caseId}/chat`, { method: "DELETE" });
    toast("Wyczyszczono rozmowę");
    renderChat(root);
  };
  $("#show-context", root).onclick = async () => {
    const box = $("#context-box", root);
    const q = input.value.trim() || history.filter((m) => m.role === "user").pop()?.content || "";
    const data = await api(`/api/cases/${caseId}/context?q=${encodeURIComponent(q)}`);
    box.hidden = false; box.open = true;
    $("pre", box).textContent = data.context;
  };
}

// ---------- start

(async () => {
  await loadCases();
  const saved = Number(localStorage.getItem("caseId"));
  if (saved && state.cases.some((c) => c.id === saved)) await openCase(saved);
})();
