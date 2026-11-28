"use strict";
let csrf = "";
const q = (selector) => document.querySelector(selector);
const message = (text) => { q("#message").textContent = text; };
const setOffline = (offline) => { q("#offline").hidden = !offline; };
const when = (seconds) => seconds ? new Date(seconds * 1000).toLocaleString("cs-CZ", { day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit" }) : "—";

async function api(url, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (csrf) headers["X-CSRF-Token"] = csrf;
  let response;
  try {
    response = await fetch(url, { ...options, headers });
  } catch (error) {
    setOffline(true);
    throw new Error("Garmin Node není dostupný.");
  }
  setOffline(false);
  if (response.status === 401 || response.status === 403) {
    csrf = "";
    q("#dashboard").hidden = true;
    q("#login").hidden = false;
    message("Relace vypršela. Přihlaste se znovu.");
    throw new Error("session expired");
  }
  // Server error bodies can originate at privileged helpers; never reflect them into the DOM.
  if (!response.ok) throw new Error("Požadavek selhal");
  return response;
}

function button(label, action) {
  const item = document.createElement("button");
  item.type = "button";
  item.textContent = label;
  item.addEventListener("click", action);
  return item;
}

async function loadDetail(session) {
  const detail = await (await api(`/api/sessions/${encodeURIComponent(session.id)}`)).json();
  const target = q("#session-detail");
  target.replaceChildren();
  for (const file of detail.files) {
    const row = document.createElement("div");
    row.className = "file-row";
    row.append(document.createTextNode(`${file.name} (${file.size} B, ${file.state}) `));
    row.append(button("Stáhnout", () => { window.location.assign(`/api/files/${encodeURIComponent(file.id)}/download`); }));
    if (file.state === "active") {
      row.append(button("Export", async () => { await api(`/api/files/${encodeURIComponent(file.id)}/export`, { method: "POST" }); message("Soubor exportován."); }));
      row.append(button("Koš", async () => { await api(`/api/files/${encodeURIComponent(file.id)}/trash`, { method: "POST" }); await loadDetail(session); }));
    } else {
      row.append(button("Obnovit", async () => { await api(`/api/files/${encodeURIComponent(file.id)}/restore`, { method: "POST" }); await loadDetail(session); }));
    }
    target.append(row);
  }
  target.append(button("Archivovat relaci", async () => { const response = await api(`/api/sessions/${encodeURIComponent(session.id)}/archive`, { method: "POST" }); const link = document.createElement("a"); link.href = URL.createObjectURL(await response.blob()); link.download = `session-${session.id}.zip`; link.click(); URL.revokeObjectURL(link.href); }));
  q("#detail").hidden = false;
}

const AUDIT_LABELS = {
  fit_import: "Stažení z hodinek", watch_delete: "Smazáno z hodinek", watch_delete_toggle: "Mazání z hodinek přepnuto",
  download: "Staženo do zařízení", download_client_added: "Nové zařízení", legacy_v1_import: "Převzata data v1",
  fit_purge: "Smazány FIT na Pi", login: "Přihlášení", logout: "Odhlášení", pin_changed: "Změna PINu",
  file_trash: "Soubor do koše", file_restore: "Soubor obnoven", file_export: "Soubor exportován",
};

async function loadAudit() {
  const rows = await (await api("/api/audit")).json();
  q("#audit").replaceChildren(...rows.map((row) => Object.assign(document.createElement("li"), {
    textContent: `${when(row.occurred_at)} — ${AUDIT_LABELS[row.action] || row.action}: ${row.result}${row.detail ? ` (${row.detail})` : ""}`,
  })));
}

const kb = (bytes) => bytes < 1024 * 1024 ? `${Math.max(0, Math.round(bytes / 1024))} kB` : bytes < 1024 ** 3 ? `${(bytes / 1048576).toFixed(1)} MB` : `${(bytes / 1024 ** 3).toFixed(1)} GB`;
const NETWORK_TEXT = { online: "online", "no-internet": "na hotspotu, bez internetu", offline: "není na hotspotu", ap: "záložní AP (jumper)" };
const ACCESS_TEXT = { tailscale: "přes Tailscale", usb: "přes USB kabel", ap: "přes AP GARMIN-NODE", local: "lokálně" };

function card(title, lines) {
  const box = document.createElement("div");
  box.className = "metric";
  box.append(Object.assign(document.createElement("strong"), { textContent: title }));
  for (const line of lines) box.append(Object.assign(document.createElement("div"), { textContent: line }));
  return box;
}

async function loadStatus() {
  const status = await (await api("/api/status")).json();
  q("#warnings").replaceChildren(...status.warnings.map((warning) =>
    Object.assign(document.createElement("li"), { className: warning.level, textContent: warning.text })));
  q("#warnings").hidden = status.warnings.length === 0;
  const net = status.network;
  const watch = status.watch;
  q("#metrics").replaceChildren(
    card("Síť", net ? [
      `Stav: ${NETWORK_TEXT[net.state] || net.state}${net.stale ? " (neaktuální)" : ""}`,
      `Hotspot: ${net.ssid || "—"}${net.signal != null ? `, signál ${net.signal} %` : ""}`,
      `Adresa: ${net.address || "—"}`,
      `Připojeno ${ACCESS_TEXT[status.access] || status.access}`,
    ] : ["Stav sítě není k dispozici"]),
    card("Hodinky", [
      `Poslední stažení: ${watch.last_import ? when(watch.last_import.at) : "—"}`,
      `Poslední mazání: ${watch.last_delete ? when(watch.last_delete.at) : "—"}`,
      `Smazáno z hodinek celkem: ${watch.deleted_total}`,
      `Mazání: ${watch.delete_enabled ? "zapnuto" : "vypnuto"}`,
    ]),
    card("SD karta", [
      `Volno: ${kb(status.storage.free_bytes)} z ${kb(status.storage.total_bytes)}`,
      `FIT souborů: ${status.storage.fit_files} (${kb(status.storage.fit_bytes)})`,
      `Relací: ${status.sessions}`,
    ]),
    card("Systém", [
      `Čas: ${status.system.time_synced ? "seřízený" : "neseřízený"}`,
      `Běží: ${status.system.uptime_seconds != null ? `${Math.floor(status.system.uptime_seconds / 3600)} h ${Math.floor(status.system.uptime_seconds % 3600 / 60)} min` : "—"}`,
      `Aktualizováno: ${when(status.system.now)}`,
    ]),
  );
}

// ---- F3: downloads to this device ------------------------------------------
const CLIENT_KEY = "gn-download-client";
const storedClient = () => { try { return JSON.parse(localStorage.getItem(CLIENT_KEY) || "null"); } catch { return null; } };
const kib = (bytes) => bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} kB` : `${(bytes / 1048576).toFixed(1)} MB`;
let pendingFiles = [];
let zipLimit = 32 * 1024 * 1024;

function defaultDeviceName() {
  const agent = navigator.userAgent;
  if (/Android/i.test(agent)) return "Telefon";
  if (/Windows/i.test(agent)) return "Windows";
  if (/Linux/i.test(agent)) return "Linux";
  return "Zařízení";
}

async function loadDownloads() {
  const client = storedClient();
  q("#device-register").hidden = Boolean(client);
  q("#device-ready").hidden = !client;
  if (!client) { q("#device-name").value ||= defaultDeviceName(); return; }
  let data;
  try {
    data = await (await api(`/api/downloads/clients/${encodeURIComponent(client.id)}/pending`)).json();
  } catch (error) {
    if (error.message === "session expired") throw error;
    localStorage.removeItem(CLIENT_KEY);  // the node no longer knows this device
    return loadDownloads();
  }
  pendingFiles = data.files; zipLimit = data.zip_limit_bytes;
  q("#device-label").textContent = `Zařízení: ${data.client.name}`;
  q("#download-summary").textContent = pendingFiles.length
    ? `Nové soubory: ${pendingFiles.length} (${kib(data.total_bytes)})`
    : "Žádné nové soubory, vše je staženo.";
  q("#download-zip").disabled = q("#sync-folder").disabled = pendingFiles.length === 0;
  q("#download-list").replaceChildren(...pendingFiles.slice(0, 200).map((file) =>
    Object.assign(document.createElement("li"), { textContent: `${file.path} (${kib(file.size)})` })));
  const folders = "showDirectoryPicker" in window;
  q("#sync-folder").hidden = q("#choose-folder").hidden = !folders;
  q("#folder-note").hidden = folders;
  q("#folder-note").textContent = "Synchronizace do složky funguje v Chrome a Edge na počítači; tady použijte ZIP.";
}

async function acknowledge(ids) {
  const client = storedClient();
  await api(`/api/downloads/clients/${encodeURIComponent(client.id)}/ack`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ file_ids: ids }) });
}

async function downloadZip() {
  const client = storedClient();
  const batch = []; let size = 0;
  for (const file of pendingFiles) { if (batch.length && size + file.size > zipLimit) break; batch.push(file); size += file.size; }
  const ids = batch.map((file) => file.id);
  const response = await api(`/api/downloads/clients/${encodeURIComponent(client.id)}/zip`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ file_ids: ids }) });
  const blob = await response.blob();
  const name = (response.headers.get("content-disposition") || "").match(/filename="?([^";]+)"?/)?.[1] || "garmin.zip";
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob); link.download = name; link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60000);
  await acknowledge(ids);
  const left = pendingFiles.length - ids.length;
  await loadDownloads();
  message(left ? `Staženo ${ids.length} souborů; zbývá ${left}, stáhněte další dávku.` : `Staženo ${ids.length} souborů.`);
}

// Folder sync (desktop Chrome/Edge): the folder handle is kept in IndexedDB.
function handleStore(mode, action) {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open("garmin-node", 1);
    open.onupgradeneeded = () => open.result.createObjectStore("handles");
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const request = action(open.result.transaction("handles", mode).objectStore("handles"));
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    };
  });
}

async function folderHandle(choose) {
  let handle = choose ? null : await handleStore("readonly", (store) => store.get("folder")).catch(() => null);
  if (!handle) {
    handle = await window.showDirectoryPicker({ id: "garmin-node", mode: "readwrite" });
    await handleStore("readwrite", (store) => store.put(handle, "folder"));
  }
  if ((await handle.queryPermission({ mode: "readwrite" })) !== "granted"
      && (await handle.requestPermission({ mode: "readwrite" })) !== "granted") {
    throw new Error("Přístup ke složce nebyl povolen.");
  }
  return handle;
}

async function sha256Hex(buffer) {
  if (!crypto.subtle) return null;  // only over HTTPS
  return [...new Uint8Array(await crypto.subtle.digest("SHA-256", buffer))].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function syncFolder(choose = false) {
  const root = await folderHandle(choose);
  let done = 0; const confirmed = [];
  for (const file of pendingFiles) {
    const [folder, name] = file.path.split("/");
    const buffer = await (await api(`/api/files/${encodeURIComponent(file.id)}/download`)).arrayBuffer();
    const digest = await sha256Hex(buffer);
    if (digest && digest !== file.sha256) throw new Error(`Kontrolní součet nesouhlasí: ${file.path}`);
    const directory = await root.getDirectoryHandle(folder, { create: true });
    const writable = await (await directory.getFileHandle(name, { create: true })).createWritable();
    await writable.write(buffer); await writable.close();
    confirmed.push(file.id); done += 1;
    message(`Synchronizuji do složky ${root.name}: ${done}/${pendingFiles.length}`);
    if (confirmed.length >= 20) await acknowledge(confirmed.splice(0));
  }
  if (confirmed.length) await acknowledge(confirmed);
  await loadDownloads();
  message(`Hotovo: ${done} souborů uloženo do složky ${root.name}.`);
}

// ---- F4: delete from the watch ----------------------------------------------
function showWatchDelete(state) {
  q("#watch-delete-toggle").checked = state.enabled;
  q("#watch-delete-folders").textContent = state.folders.join(", ");
  q("#watch-delete-status").textContent = `${state.enabled ? "Zapnuto." : "Vypnuto."} Smazáno z hodinek celkem: ${state.deleted_total}.`;
}

async function loadWatchDelete() {
  showWatchDelete(await (await api("/api/settings/watch-delete")).json());
}

async function loadSessions() {
  const sessions = await (await api("/api/sessions")).json();
  q("#sessions").replaceChildren(...sessions.map((session) => {
    const item = document.createElement("li");
    const summary = session.file_count != null ? ` — ${session.file_count} souborů${session.folders?.length ? ` (${session.folders.join(", ")})` : ""}` : "";
    item.append(document.createTextNode(`${session.label}${summary} `));
    item.append(button("Detail", () => loadDetail(session))); return item;
  }));
  if (!sessions.length) q("#sessions").replaceChildren(Object.assign(document.createElement("li"), { textContent: "Zatím žádné relace." }));
}

async function load() {
  await loadStatus();
  // One failing panel must not hide the others or look like a failed login.
  const results = await Promise.allSettled([loadSessions(), loadDownloads(), loadWatchDelete(), loadAudit()]);
  const failed = results.filter((result) => result.status === "rejected");
  if (failed.some((result) => result.reason?.message === "session expired")) throw new Error("session expired");
  if (failed.length) message("Část přehledu se nepodařilo načíst.");
}

q("#login-button").addEventListener("click", async () => {
  let response;
  try {
    response = await fetch("/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pin: q("#pin").value }) });
  } catch { setOffline(true); message("Garmin Node není dostupný."); return; }
  setOffline(false);
  if (!response.ok) { message(response.status === 401 ? "Přihlášení odmítnuto (špatný PIN nebo dočasné zablokování)." : "Přihlášení se nepodařilo."); return; }
  csrf = (await response.json()).csrf_token;
  q("#pin").value = "";
  q("#login").hidden = true; q("#dashboard").hidden = false; message("");
  try { await load(); } catch (error) { if (error.message !== "session expired") message("Část přehledu se nepodařilo načíst."); }
});
q("#logout").addEventListener("click", async () => { try { await api("/api/auth/logout", { method: "POST" }); } catch (_) {} csrf = ""; q("#dashboard").hidden = true; q("#login").hidden = false; });
q("#load-audit").addEventListener("click", () => loadAudit().catch((error) => message(error.message)));
q("#change-pin").addEventListener("click", async () => { try { await api("/api/auth/pin", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ current_pin: q("#current-pin").value, new_pin: q("#new-pin").value, confirm_pin: q("#confirm-pin").value }) }); csrf = ""; q("#dashboard").hidden = true; q("#login").hidden = false; message("PIN změněn. Přihlaste se znovu."); } catch (error) { message(error.message); } });
q("#register-device").addEventListener("click", async () => { try { const client = await (await api("/api/downloads/clients", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: q("#device-name").value }) })).json(); localStorage.setItem(CLIENT_KEY, JSON.stringify(client)); await loadDownloads(); } catch (error) { message(error.message); } });
q("#download-zip").addEventListener("click", () => downloadZip().catch((error) => message(error.message)));
q("#sync-folder").addEventListener("click", () => syncFolder(false).catch((error) => message(error.name === "AbortError" ? "Výběr složky zrušen." : error.message)));
q("#choose-folder").addEventListener("click", () => syncFolder(true).catch((error) => message(error.name === "AbortError" ? "Výběr složky zrušen." : error.message)));
q("#forget-device").addEventListener("click", async () => { localStorage.removeItem(CLIENT_KEY); await handleStore("readwrite", (store) => store.delete("folder")).catch(() => {}); await loadDownloads(); message("Zařízení zapomenuto; při dalším pojmenování dostane všechny soubory znovu."); });
q("#watch-delete-toggle").addEventListener("change", async (event) => {
  const enabled = event.target.checked;
  if (enabled && !confirm("Při každém připojení hodinek se po stažení smažou z hodinek celé složky Activity a Location. Pokračovat?")) { event.target.checked = false; return; }
  try { showWatchDelete(await (await api("/api/settings/watch-delete", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled }) })).json()); message(enabled ? "Mazání z hodinek zapnuto." : "Mazání z hodinek vypnuto."); }
  catch (error) { event.target.checked = !enabled; message(error.message); }
});

// Refresh the overview every 30 s while it is visible.
setInterval(() => {
  if (csrf && !q("#dashboard").hidden && document.visibilityState === "visible") {
    loadStatus().catch(() => {});
  }
}, 30000);

// PWA: offline shell and install support (HTTPS only, e.g. via Tailscale).
if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}

// Show the "not reachable" checklist right away when the node cannot be reached.
fetch("/api/auth/session").then(() => setOffline(false)).catch(() => setOffline(true));
