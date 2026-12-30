/* Extract single-use boot ticket from URL fragment (never sent over HTTP) and clean address bar immediately */
const hashParams = new URLSearchParams(window.location.hash ? window.location.hash.slice(1) : "");
const BOOT_TICKET = hashParams.get("boot") || "";
let UI_CSRF_TOKEN = "";
if (BOOT_TICKET) {
  history.replaceState({}, document.title, window.location.pathname);
}

const appState = {
  settings: {
    download_dir: "",
    organize_by_site: false,
    max_concurrent: 2,
    default_format: "mp4",
    default_quality: "best",
    default_subtitles: "none",
    default_preset_id: "video_1080_mp4",
    default_embed_metadata: false,
    rate_limit_mbps: 0,
    auto_capture_on_focus: true,
    close_to_tray: true,
    discreet_mode: false,
  },
  presets: [],
  defaultPreset: null,
  downloads: [],
  tabs: [],
  clients: [],
  selectedTabKey: "auto", // "auto" or "<client_id>:<tab_id>"
  capture: null,
  extension: { connected: false, count: 0, clients: [], info: {} },
  extensionDir: "",
  ffmpeg: { available: false },
  ytdlpVersion: "",
  multiSelect: false,
  selectedZones: new Map(), // "<client_id>|<url>" -> {url, page_url, title, client_id, tab_id}
  lastFocusCaptureAt: 0,
  settingsLoaded: false,
  prevDownloadStatus: new Map(), // id -> status
  unreadHistoryErrors: 0,
  isLogoAnimating: false,
  activeTab: "picker",
  ws: null,
};

const AUDIO_FORMATS = new Set(["mp3", "m4a"]);
const AUDIO_QUALITIES = [
  { value: "best", label: "Meilleure qualité audio (320 kbps)" },
  { value: "320", label: "320 kbps (Très haute)" },
  { value: "256", label: "256 kbps (Haute)" },
  { value: "192", label: "192 kbps (Standard)" },
  { value: "128", label: "128 kbps (Compact)" },
  { value: "96", label: "96 kbps (Léger)" },
];
const DEFAULT_VIDEO_QUALITIES = [
  { value: "best", label: "Meilleure disponible" },
  { value: "2160", label: "2160p (4K)" },
  { value: "1440", label: "1440p (2K)" },
  { value: "1080", label: "1080p (Full HD)" },
  { value: "720", label: "720p (HD)" },
  { value: "480", label: "480p" },
];

function populateQualitySelect(selectEl, formatValue, videoOptions, preferredValue = "best") {
  if (!selectEl) return;
  const isAudio = AUDIO_FORMATS.has(String(formatValue || "").toLowerCase());
  const options = isAudio ? AUDIO_QUALITIES : (videoOptions && videoOptions.length ? videoOptions : DEFAULT_VIDEO_QUALITIES);
  const hasPreferred = options.some((o) => String(o.value) === String(preferredValue));
  const selected = hasPreferred ? String(preferredValue) : "best";
  selectEl.innerHTML = options
    .map((q) => {
      const sz = !isAudio && q.filesize ? ` — ~${formatBytes(q.filesize)}` : "";
      const sel = String(q.value) === selected ? "selected" : "";
      return `<option value="${escapeHtml(q.value)}" ${sel}>${escapeHtml(q.label + sz)}</option>`;
    })
    .join("");
}

function $(id) {
  return document.getElementById(id);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function toast(msg, kind = "info") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $("toast-container").appendChild(el);
  setTimeout(() => el.remove(), 3500);
}

function formatBytes(bytes) {
  if (!bytes || bytes <= 0) return "";
  const units = ["o", "Ko", "Mo", "Go"];
  let v = bytes;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function formatSpeed(bps) {
  return bps && bps > 0 ? `${formatBytes(bps)}/s` : "";
}

function formatEta(sec) {
  if (sec === null || sec === undefined || sec < 0) return "";
  const s = Math.round(sec);
  const m = Math.floor(s / 60);
  return m > 0 ? `${m}m ${String(s % 60).padStart(2, "0")}s` : `${s}s`;
}

function formatHms(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return "";
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function parseHmsSeconds(raw) {
  const txt = String(raw || "").trim();
  if (!txt) return null;
  const m = txt.match(/^(?:(\d{1,3}):)?(\d{1,2}):(\d{2}(?:\.\d+)?)$/);
  if (!m) return NaN;
  const h = m[1] ? Number(m[1]) : 0;
  const min = Number(m[2]);
  const sec = Number(m[3]);
  if (min >= 60 || sec >= 60) return NaN;
  return h * 3600 + min * 60 + sec;
}

function getDefaultPreset() {
  if (appState.defaultPreset) return appState.defaultPreset;
  const def = (appState.presets || []).find((p) => p.is_default);
  if (def) return def;
  return {
    id: appState.settings.default_preset_id || "video_1080_mp4",
    name: "Par défaut",
    format: appState.settings.default_format || "mp4",
    quality: appState.settings.default_quality || "best",
    subtitle_mode: appState.settings.default_subtitles || "none",
    subtitle_lang: null,
    embed_metadata: Boolean(appState.settings.default_embed_metadata),
  };
}

function presetSummary(p) {
  const isAudio = AUDIO_FORMATS.has(String(p.format || "").toLowerCase());
  const parts = [String(p.format || "").toUpperCase()];
  if (p.quality === "best") parts.push(isAudio ? "Meilleure audio" : "Qualité max");
  else parts.push(isAudio ? `${p.quality} kbps` : `${p.quality}p`);
  if (!isAudio && p.subtitle_mode && p.subtitle_mode !== "none") {
    parts.push(p.subtitle_mode === "embed" ? "Sous-titres intégrés" : "Sous-titres .srt");
  }
  if (p.embed_metadata) parts.push("Pochette + métadonnées");
  return parts.join(" · ");
}

function renderPresetsList() {
  const listEl = $("presets-list");
  if (!listEl) return;
  const presets = appState.presets || [];
  if (!presets.length) {
    listEl.innerHTML = `<div class="hint-inline">Aucun préréglage disponible.</div>`;
    return;
  }
  listEl.innerHTML = presets
    .map(
      (p) => `
        <div class="preset-row ${p.is_default ? "is-default" : ""}">
          <div class="preset-info">
            <div class="preset-name">
              <span>${escapeHtml(p.name)}</span>
              ${p.is_default ? `<span class="chip chip-default">★ Par défaut</span>` : ""}
              ${p.built_in ? `<span class="chip">Intégré</span>` : `<span class="chip chip-ok">Perso</span>`}
            </div>
            <div class="preset-meta">${escapeHtml(presetSummary(p))}</div>
          </div>
          <div class="preset-actions">
            ${p.is_default ? "" : `<button type="button" class="btn btn-ghost btn-sm" data-preset-action="default" data-preset-id="${escapeHtml(p.id)}">Définir par défaut</button>`}
            ${p.built_in ? "" : `
              <button type="button" class="btn btn-ghost btn-sm" data-preset-action="edit" data-preset-id="${escapeHtml(p.id)}">Modifier</button>
              <button type="button" class="btn btn-danger-ghost btn-sm" data-preset-action="delete" data-preset-id="${escapeHtml(p.id)}">Supprimer</button>
            `}
          </div>
        </div>
      `
    )
    .join("");
}

function openPresetForm(preset = null) {
  const form = $("preset-form");
  if (!form) return;
  form.classList.remove("hidden");
  $("preset-edit-id").value = preset ? preset.id : "";
  $("preset-name").value = preset ? preset.name : "";
  const fmt = preset ? preset.format : "mp4";
  $("preset-format").value = fmt;
  populateQualitySelect($("preset-quality"), fmt, DEFAULT_VIDEO_QUALITIES, preset ? preset.quality : "1080");
  const isAudio = AUDIO_FORMATS.has(fmt);
  $("preset-sub-mode").disabled = isAudio;
  $("preset-sub-mode").value = isAudio ? "none" : (preset ? preset.subtitle_mode || "none" : "none");
  $("preset-embed-meta").checked = preset ? Boolean(preset.embed_metadata) : true;
  $("preset-name").focus();
}

function closePresetForm() {
  const form = $("preset-form");
  if (form) form.classList.add("hidden");
}

function statusLabel(status) {
  return {
    queued: "En attente",
    downloading: "Téléchargement…",
    processing: "Fusion / conversion…",
    completed: "Terminé",
    error: "Erreur",
    cancelled: "Annulé",
  }[status] || status;
}

async function establishUiSession() {
  const res = await fetch("/api/auth/ui-session", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ticket: BOOT_TICKET || null }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data.csrf_token) {
    throw new Error(data.detail || "Impossible d'ouvrir la session UI locale.");
  }
  UI_CSRF_TOKEN = data.csrf_token;
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    credentials: "same-origin",
    headers: {
      "Content-Type": "application/json",
      "X-WebAspi-CSRF": UI_CSRF_TOKEN,
      ...(options.headers || {}),
    },
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `Erreur HTTP ${res.status}`);
  }
  return data;
}

function switchTab(tab) {
  appState.activeTab = tab;
  if (tab === "history") {
    appState.unreadHistoryErrors = 0;
    renderHistoryErrorBadge();
  }
  document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
}

function renderHistoryErrorBadge() {
  const errBadge = $("badge-history-err");
  if (!errBadge) return;
  errBadge.textContent = String(appState.unreadHistoryErrors);
  errBadge.classList.toggle("hidden", appState.unreadHistoryErrors === 0);
}

function trackDownloadTransitions(items) {
  const activeStates = new Set(["queued", "downloading", "processing"]);
  const nextMap = new Map();
  for (const d of items || []) {
    const prev = appState.prevDownloadStatus.get(d.id);
    if (prev && activeStates.has(prev)) {
      if (d.status === "error") {
        toast(`Échec : ${d.title || "Vidéo"} — ${d.error || "Erreur"}`, "error");
        if (appState.activeTab !== "history") {
          appState.unreadHistoryErrors += 1;
          renderHistoryErrorBadge();
        }
      } else if (d.status === "completed") {
        toast(`Téléchargement terminé : ${d.title || "Vidéo"}`, "success");
      }
    }
    nextMap.set(d.id, d.status);
  }
  appState.prevDownloadStatus = nextMap;
}

function renderPrivacy() {
  const on = Boolean(appState.settings.discreet_mode);
  const btn = $("btn-discreet");
  btn.classList.toggle("active", on);
  $("discreet-label").textContent = on ? "Mode discret : ON" : "Mode discret : OFF";
  $("discreet-banner").classList.toggle("hidden", !on);
}

function parseTabKey(tabKey) {
  if (!tabKey || tabKey === "auto") return null;
  const idx = String(tabKey).lastIndexOf(":");
  if (idx <= 0) return null;
  const client_id = String(tabKey).slice(0, idx);
  const tab_id = Number(String(tabKey).slice(idx + 1));
  if (!client_id || !Number.isFinite(tab_id)) return null;
  return { client_id, tab_id };
}

function updateBrandLogoAnimation(isDownloading) {
  const active = Boolean(isDownloading);
  if (active === appState.isLogoAnimating) return;
  appState.isLogoAnimating = active;
  const wrap = $("brand-logo-wrap");
  const animImg = $("brand-logo-anim");
  if (!wrap || !animImg) return;
  if (active) {
    animImg.src = `/static/assets/logo_anim.webp?t=${Date.now()}`;
    wrap.classList.add("is-downloading");
  } else {
    wrap.classList.remove("is-downloading");
    animImg.removeAttribute("src");
  }
}

function renderStatus() {
  const ext = $("ext-status");
  const clients = (appState.extension && appState.extension.clients) || [];
  const count = (appState.extension && appState.extension.count) || clients.length || 0;
  if (appState.extension && appState.extension.connected) {
    if (count > 1) {
      const names = clients.map((c) => c.profile_label || c.browser).join(", ");
      ext.innerHTML = `<span class="dot ok"></span><span title="${escapeHtml(names)}">${count} profils connectés</span>`;
    } else {
      const label =
        (clients[0] && clients[0].profile_label) ||
        (appState.extension.info && appState.extension.info.browser) ||
        "Navigateur";
      ext.innerHTML = `<span class="dot ok"></span><span>${escapeHtml(label)} connecté</span>`;
    }
  } else {
    ext.innerHTML = `<span class="dot warn"></span><span>Extension déconnectée</span>`;
  }

  const profilesBox = $("connected-profiles-list");
  if (profilesBox) {
    if (!clients.length) {
      profilesBox.innerHTML = `<div class="hint-inline">Aucun profil connecté pour le moment.</div>`;
    } else {
      profilesBox.innerHTML = clients
        .map(
          (c) => `
            <div class="status-pill">
              <span class="dot ok"></span>
              <span><strong>${escapeHtml(c.profile_label || c.browser)}</strong>${c.version ? " · v" + escapeHtml(c.version) : ""}</span>
            </div>
          `
        )
        .join("");
    }
  }

  const ff = $("ffmpeg-status");
  ff.innerHTML = appState.ffmpeg && appState.ffmpeg.available
    ? `<span class="dot ok"></span><span>FFmpeg prêt</span>`
    : `<span class="dot warn"></span><span>FFmpeg absent</span>`;

  if (appState.extensionDir) $("ext-path-box").textContent = appState.extensionDir;
  if (appState.ytdlpVersion) $("ytdlp-version").textContent = appState.ytdlpVersion;

  const activeCount = appState.downloads.filter((d) => ["queued", "downloading", "processing"].includes(d.status)).length;
  const badge = $("badge-queue");
  badge.textContent = String(activeCount);
  badge.classList.toggle("hidden", activeCount === 0);

  const isDownloading = appState.downloads.some((d) => d.status === "downloading" || d.status === "processing");
  updateBrandLogoAnimation(isDownloading);
}

function renderTabsSelect() {
  const sel = $("tab-select");
  const prev = appState.selectedTabKey || "auto";
  const autoOption = `<option value="auto">★ Onglet actif (suit le dernier profil Chrome utilisé)</option>`;
  if (!appState.tabs.length) {
    sel.innerHTML = autoOption;
    sel.value = "auto";
    return;
  }

  const groups = new Map();
  for (const t of appState.tabs) {
    const label = t.profile_label || "Navigateur";
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label).push(t);
  }

  const renderOpt = (t) => {
    const sc = t.stream_count ? ` [${t.stream_count} flux]` : "";
    const activeMark = t.active ? "● " : "";
    const val = t.tab_key || `${t.client_id || "default"}:${t.id}`;
    return `<option value="${escapeHtml(val)}">${escapeHtml(activeMark + t.domain + " — " + t.title.slice(0, 56) + sc)}</option>`;
  };

  let bodyHtml = "";
  if (groups.size > 1) {
    for (const [label, list] of groups.entries()) {
      bodyHtml += `<optgroup label="${escapeHtml(label)}">${list.map(renderOpt).join("")}</optgroup>`;
    }
  } else {
    bodyHtml = appState.tabs.map(renderOpt).join("");
  }

  sel.innerHTML = autoOption + bodyHtml;
  const hasPrev = prev === "auto" || appState.tabs.some((t) => (t.tab_key || `${t.client_id || "default"}:${t.id}`) === prev);
  appState.selectedTabKey = hasPrev ? prev : "auto";
  sel.value = appState.selectedTabKey;
}

function renderBatchBar() {
  const bar = $("batch-bar");
  const count = appState.selectedZones.size;
  $("batch-count").textContent = `${count} vidéo(s) sélectionnée(s)`;
  bar.classList.toggle("hidden", count === 0);
}

function fillBlankZonesFromScreenshot(imgEl, zones) {
  if (!imgEl || !imgEl.naturalWidth || !imgEl.naturalHeight || !zones || !zones.length) return;
  let ctx = null;
  let cw = 0;
  let ch = 0;
  try {
    const scale = Math.min(1, 480 / imgEl.naturalWidth);
    cw = Math.max(32, Math.round(imgEl.naturalWidth * scale));
    ch = Math.max(18, Math.round(imgEl.naturalHeight * scale));
    const canvas = document.createElement("canvas");
    canvas.width = cw;
    canvas.height = ch;
    ctx = canvas.getContext("2d", { willReadFrequently: true });
    if (!ctx) return;
    ctx.drawImage(imgEl, 0, 0, cw, ch);
  } catch {
    return;
  }

  const layer = $("zones-layer");
  if (!layer) return;

  zones.forEach((z, idx) => {
    const preview = z.preview_data_url || z.preview_url || "";
    if (!preview) return;
    const x = Math.max(0, Math.floor(z.nx * cw));
    const y = Math.max(0, Math.floor(z.ny * ch));
    const w = Math.max(4, Math.min(cw - x, Math.floor(z.nw * cw)));
    const h = Math.max(4, Math.min(ch - y, Math.floor(z.nh * ch)));
    if (w < 4 || h < 4) return;

    let stdDev = 999;
    try {
      const pixels = ctx.getImageData(x, y, w, h).data;
      const step = Math.max(4, Math.floor(pixels.length / (4 * 280)) * 4);
      let sum = 0;
      let sumSq = 0;
      let count = 0;
      for (let i = 0; i < pixels.length; i += step) {
        const lum = 0.299 * pixels[i] + 0.587 * pixels[i + 1] + 0.114 * pixels[i + 2];
        sum += lum;
        sumSq += lum * lum;
        count++;
      }
      if (count > 0) {
        const mean = sum / count;
        stdDev = Math.sqrt(Math.max(0, sumSq / count - mean * mean));
      }
    } catch {
      return;
    }

    // Inject preview image only when the screenshot rectangle is black/flat/blank
    if (stdDev < 14) {
      const box = layer.querySelector(`.zone-box[data-zone-idx="${idx}"]`);
      if (box && !box.querySelector(".zone-preview-img")) {
        const pImg = document.createElement("img");
        pImg.className = "zone-preview-img";
        pImg.src = preview;
        pImg.alt = "";
        pImg.referrerPolicy = "no-referrer";
        pImg.onerror = () => pImg.remove();
        box.prepend(pImg);
      }
    }
  });
}

function renderCapture() {
  const cap = appState.capture;
  if (!cap || !cap.screenshot_data_url) {
    $("viewport-empty").classList.remove("hidden");
    $("viewport-stage").classList.add("hidden");
    return;
  }
  $("viewport-empty").classList.add("hidden");
  $("viewport-stage").classList.remove("hidden");

  const imgEl = $("viewport-img");
  const zones = cap.zones || [];
  const streams = cap.streams || [];
  const profileBadge = cap.profile_label ? `<span class="chip chip-ok">${escapeHtml(cap.profile_label)}</span> ` : "";
  $("picker-meta").innerHTML = `
    <span>${profileBadge}<strong>${escapeHtml(cap.title || cap.url || "")}</strong></span>
    <span>${zones.length} zone(s) · ${streams.length} flux réseau</span>
  `;

  const capCid = cap.client_id || "default";
  const layer = $("zones-layer");
  layer.innerHTML = zones
    .map((z, idx) => {
      const isSelected = appState.selectedZones.has(`${capCid}|${z.url}`);
      const label = z.kind === "player" || z.kind === "iframe"
        ? "Lecteur"
        : z.is_playlist || z.kind === "playlist"
          ? "Playlist"
          : "Vignette";
      return `
        <div
          class="zone-box kind-${escapeHtml(z.kind || "thumbnail")} ${isSelected ? "selected" : ""}"
          data-zone-idx="${idx}"
          title="${escapeHtml(z.title || z.url)}"
          style="left:${z.nx * 100}%;top:${z.ny * 100}%;width:${z.nw * 100}%;height:${z.nh * 100}%;"
        >
          <span class="zone-tag">${isSelected ? "✓ " : ""}${escapeHtml(label)}${z.title ? " · " + escapeHtml(z.title.slice(0, 34)) : ""}</span>
        </div>
      `;
    })
    .join("");

  imgEl.onload = () => fillBlankZonesFromScreenshot(imgEl, zones);
  if (imgEl.src === cap.screenshot_data_url && imgEl.complete && imgEl.naturalWidth > 0) {
    fillBlankZonesFromScreenshot(imgEl, zones);
  } else {
    imgEl.src = cap.screenshot_data_url;
  }
}

function renderDownloadCard(d, isHistory) {
  const pct = Math.max(0, Math.min(100, Number(d.progress || 0)));
  const fillClass = d.status === "completed" ? "done" : d.status === "error" || d.status === "cancelled" ? "error" : "";
  const parts = [statusLabel(d.status), (d.format || "").toUpperCase()];
  if (d.quality && d.quality !== "best") {
    parts.push(AUDIO_FORMATS.has(String(d.format || "").toLowerCase()) ? `${d.quality} kbps` : `${d.quality}p`);
  }
  if (d.site_name) parts.push(d.site_name);
  if (d.discreet) parts.push("Discret");
  const size = d.total_bytes ? `${formatBytes(d.downloaded_bytes)} / ${formatBytes(d.total_bytes)}` : formatBytes(d.downloaded_bytes);
  if (size) parts.push(size);
  const spd = formatSpeed(d.speed_bps);
  if (spd) parts.push(spd);
  const eta = formatEta(d.eta_seconds);
  if (eta && d.status === "downloading") parts.push(`ETA ${eta}`);

  let actions = "";
  if (!isHistory) {
    actions = `<button class="btn btn-danger btn-sm" data-action="cancel-dl" data-id="${escapeHtml(d.id)}">Annuler</button>`;
  } else {
    if (d.status === "completed") {
      actions += `<button class="btn btn-primary btn-sm" data-action="open-dl" data-id="${escapeHtml(d.id)}">Lire</button>`;
    } else {
      actions += `<button class="btn btn-primary btn-sm" data-action="retry-dl" data-id="${escapeHtml(d.id)}">Réessayer</button>`;
    }
    actions += `<button class="btn btn-ghost btn-sm" data-action="reveal-dl" data-id="${escapeHtml(d.id)}">Dossier</button>`;
    actions += `<button class="btn btn-ghost btn-sm" data-action="del-dl" data-id="${escapeHtml(d.id)}">✕</button>`;
  }

  return `
    <div class="item-card">
      <div class="item-top">
        <div class="item-info">
          <div class="item-title" title="${escapeHtml(d.title)}">${escapeHtml(d.title)}</div>
          <div class="item-sub" title="${escapeHtml(d.file_path || d.url)}">${escapeHtml(d.file_path || d.url)}</div>
        </div>
        <div class="item-actions">${actions}</div>
      </div>
      <div class="progress-track"><div class="progress-fill ${fillClass}" style="width:${pct}%"></div></div>
      <div class="progress-meta"><span>${escapeHtml(parts.join(" · "))}</span><span>${pct.toFixed(0)}%</span></div>
      ${d.error ? `<div class="alert alert-danger">${escapeHtml(d.error)}</div>` : ""}
    </div>
  `;
}

function renderDownloads() {
  const active = appState.downloads.filter((d) => ["queued", "downloading", "processing"].includes(d.status));
  const done = appState.downloads.filter((d) => !["queued", "downloading", "processing"].includes(d.status));
  $("queue-list").innerHTML = active.length
    ? active.map((d) => renderDownloadCard(d, false)).join("")
    : `<div class="empty-state">Aucun téléchargement en cours.</div>`;
  $("history-list").innerHTML = done.length
    ? done.map((d) => renderDownloadCard(d, true)).join("")
    : `<div class="empty-state">Historique vide.</div>`;
}

function populateSettingsForm() {
  if (appState.settingsLoaded) return;
  $("setting-download-dir").value = appState.settings.download_dir || "";
  const defFmt = appState.settings.default_format || "mp4";
  $("setting-default-format").value = defFmt;
  populateQualitySelect(
    $("setting-default-quality"),
    defFmt,
    DEFAULT_VIDEO_QUALITIES,
    appState.settings.default_quality || "best"
  );
  $("setting-max-concurrent").value = String(appState.settings.max_concurrent || 2);
  if ($("setting-rate-limit")) {
    $("setting-rate-limit").value = String(appState.settings.rate_limit_mbps ?? 0);
  }
  $("setting-organize-site").checked = Boolean(appState.settings.organize_by_site);
  $("setting-auto-capture").checked = Boolean(appState.settings.auto_capture_on_focus);
  $("setting-close-tray").checked = Boolean(appState.settings.close_to_tray);
  appState.settingsLoaded = true;
}

/* Modal helpers */
function openModal(title, html) {
  $("modal-title").textContent = title;
  $("modal-body").innerHTML = html;
  $("resolve-modal").classList.remove("hidden");
}

function closeModal() {
  $("resolve-modal").classList.add("hidden");
}

function renderResolveModal(data, retryFn = null) {
  if (data.status === "drm_protected") {
    openModal("Contenu protégé par DRM", `<div class="alert alert-danger">${escapeHtml(data.message)}</div>`);
    return;
  }
  if (data.status === "needs_playback") {
    openModal(
      "Lecture requise",
      `
        <div class="alert alert-warn">${escapeHtml(data.message)}</div>
        <div class="field-actions">
          <button class="btn btn-primary" id="modal-retry-btn">Réessayer après lecture</button>
        </div>
      `
    );
    $("modal-retry-btn").onclick = () => {
      if (retryFn) retryFn();
    };
    return;
  }
  if (data.status === "error") {
    openModal("Analyse impossible", `<div class="alert alert-danger">${escapeHtml(data.message || "Erreur inconnue.")}</div>`);
    return;
  }
  if (data.status === "playlist") {
    const entries = data.entries || [];
    const modalTitle = data.is_carousel
      ? `Carrousel / Stories — ${data.title} (${entries.length} vidéos)`
      : `Playlist — ${data.title} (${entries.length})`;
    openModal(
      modalTitle,
      `
        <div class="grid-3">
          <div class="field">
            <label>Format</label>
            <select id="pl-format">
              <option value="mp4">MP4</option>
              <option value="mkv">MKV</option>
              <option value="m4a">M4A (audio)</option>
              <option value="mp3">MP3 (audio)</option>
            </select>
          </div>
          <div class="field">
            <label>Qualité</label>
            <select id="pl-quality">
              <option value="best">Meilleure</option>
              <option value="1080">1080p</option>
              <option value="720">720p</option>
              <option value="480">480p</option>
            </select>
          </div>
          <div class="field">
            <label>Sélection</label>
            <div class="inline-row">
              <button class="btn btn-ghost btn-sm" id="pl-check-all">Tout</button>
              <button class="btn btn-ghost btn-sm" id="pl-check-none">Aucun</button>
            </div>
          </div>
        </div>
        <div class="playlist-list">
          ${entries.map((e, i) => {
            const isPreferred = data.preferred_item && e.playlist_item === data.preferred_item;
            return `
            <label class="playlist-row">
              <input type="checkbox" class="pl-item-chk" data-idx="${i}" checked />
              <span class="pl-title">${escapeHtml(e.title)}${isPreferred ? ' <span class="chip chip-ok">affichée</span>' : ""}</span>
              <span class="pl-dur">${escapeHtml(e.duration_text || "")}</span>
            </label>
          `;
          }).join("")}
        </div>
        <div class="field-actions">
          <button class="btn btn-primary" id="pl-enqueue-btn">Télécharger la sélection</button>
        </div>
      `
    );
    $("pl-check-all").onclick = () => document.querySelectorAll(".pl-item-chk").forEach((c) => { c.checked = true; });
    $("pl-check-none").onclick = () => document.querySelectorAll(".pl-item-chk").forEach((c) => { c.checked = false; });
    const plFmtSel = $("pl-format");
    const plQualSel = $("pl-quality");
    populateQualitySelect(plQualSel, plFmtSel.value, DEFAULT_VIDEO_QUALITIES, "best");
    plFmtSel.onchange = () => populateQualitySelect(plQualSel, plFmtSel.value, DEFAULT_VIDEO_QUALITIES, "best");
    $("pl-enqueue-btn").onclick = async () => {
      const selected = [];
      document.querySelectorAll(".pl-item-chk:checked").forEach((c) => {
        const e = entries[Number(c.dataset.idx)];
        if (e) {
          selected.push({
            url: e.url,
            page_url: data.page_url || e.url,
            title: e.title,
            format: $("pl-format").value,
            quality: $("pl-quality").value,
            playlist_item: e.playlist_item || null,
            use_cookies: data.use_cookies !== false,
            client_id: data.client_id || (appState.capture ? appState.capture.client_id : null),
            tab_id: data.tab_id ?? (appState.capture ? appState.capture.tab_id : null),
            source: data.is_carousel ? "carousel" : "playlist",
          });
        }
      });
      if (!selected.length) return;
      await api("/api/downloads/batch", { method: "POST", body: JSON.stringify({ items: selected }) });
      toast(`${selected.length} vidéo(s) ajoutée(s) à la file.`, "success");
      closeModal();
      switchTab("queue");
      await refreshDownloads();
    };
    return;
  }

  if (data.status === "candidates") {
    const cands = data.candidates || [];
    openModal(
      data.title || "Flux détectés",
      `
        <div class="list-stack">
          ${cands.map((c, idx) => `
            <div class="item-card">
              <div class="item-top">
                <div class="item-info">
                  <div class="item-title">${escapeHtml((c.type || "video").toUpperCase())}${c.size_bytes ? " · " + formatBytes(c.size_bytes) : ""}</div>
                  <div class="item-sub">${escapeHtml(c.url)}</div>
                </div>
                <button class="btn btn-primary btn-sm" data-cand-idx="${idx}">Télécharger</button>
              </div>
            </div>
          `).join("")}
        </div>
      `
    );
    document.querySelectorAll("[data-cand-idx]").forEach((btn) => {
      btn.onclick = async () => {
        const c = cands[Number(btn.dataset.candIdx)];
        await api("/api/downloads", {
          method: "POST",
          body: JSON.stringify({
            url: c.url,
            page_url: data.page_url,
            title: data.title || "Vidéo",
            format: appState.settings.default_format,
            quality: appState.settings.default_quality,
            client_id: data.client_id || (appState.capture ? appState.capture.client_id : null),
            tab_id: data.tab_id ?? (appState.capture ? appState.capture.tab_id : null),
            headers: (c.initiator || data.page_url) ? { Referer: c.initiator || data.page_url } : {},
            source: "picker",
          }),
        });
        toast("Ajouté à la file d'attente.", "success");
        closeModal();
        switchTab("queue");
        await refreshDownloads();
      };
    });
    return;
  }

  // Standard "ok" format selector view
  const qualities = data.qualities && data.qualities.length
    ? data.qualities
    : [{ value: "best", label: "Meilleure qualité disponible" }];
  const subs = data.subtitles || [];
  const rawFormats = data.raw_formats || [];
  const defPreset = getDefaultPreset();
  const fmtDef = defPreset.format || appState.settings.default_format || "mp4";
  const qualDef = defPreset.quality || appState.settings.default_quality || "best";
  const subDef = defPreset.subtitle_mode || "none";
  const embedMetaDef = Boolean(defPreset.embed_metadata);
  const initialTitle = data.title || "Vidéo";
  const endPrefill = data.duration ? formatHms(Number(data.duration)) : "";
  const presets = appState.presets || [];

  const thumbHtml = data.thumbnail
    ? `<img class="thumb" src="${escapeHtml(data.thumbnail)}" alt="" />`
    : `<div class="thumb-placeholder">${escapeHtml((data.site_name || "VIDÉO").toUpperCase())}</div>`;

  openModal(
    "Choisir la qualité et le format",
    `
      <div class="resolve-top">
        ${thumbHtml}
        <div class="field">
          <label for="dl-title-input">Nom du fichier</label>
          <input type="text" id="dl-title-input" value="${escapeHtml(initialTitle)}" />
          <div class="meta-chips">
            ${data.site_name ? `<span class="chip">${escapeHtml(data.site_name)}</span>` : ""}
            ${data.duration_text ? `<span class="chip">${escapeHtml(data.duration_text)}</span>` : ""}
            <span class="chip chip-ok">Non protégé</span>
            ${data.has_playlist_url ? `<button class="btn btn-ghost btn-sm" id="btn-load-playlist">Charger la playlist</button>` : ""}
          </div>
        </div>
      </div>

      ${presets.length ? `
        <div class="field">
          <label for="dl-preset-sel">Préréglage rapide</label>
          <select id="dl-preset-sel">
            ${presets.map((p) => `<option value="${escapeHtml(p.id)}" ${p.id === defPreset.id ? "selected" : ""}>${escapeHtml(p.name)}${p.is_default ? " ★" : ""}</option>`).join("")}
          </select>
        </div>
      ` : ""}

      <div class="grid-3">
        <div class="field">
          <label for="dl-format-sel">Format</label>
          <select id="dl-format-sel">
            <option value="mp4" ${fmtDef === "mp4" ? "selected" : ""}>MP4 (vidéo)</option>
            <option value="mkv" ${fmtDef === "mkv" ? "selected" : ""}>MKV (vidéo)</option>
            <option value="m4a" ${fmtDef === "m4a" ? "selected" : ""}>M4A (audio)</option>
            <option value="mp3" ${fmtDef === "mp3" ? "selected" : ""}>MP3 (audio)</option>
          </select>
        </div>
        <div class="field">
          <label for="dl-quality-sel" id="dl-quality-label">${AUDIO_FORMATS.has(fmtDef) ? "Qualité audio" : "Qualité vidéo"}</label>
          <select id="dl-quality-sel"></select>
        </div>
        <div class="field">
          <label for="dl-sub-mode">Sous-titres</label>
          <select id="dl-sub-mode" ${subs.length ? "" : "disabled"}>
            <option value="none" ${subDef === "none" ? "selected" : ""}>Aucun</option>
            <option value="embed" ${subDef === "embed" ? "selected" : ""}>Intégrés dans la vidéo</option>
            <option value="srt" ${subDef === "srt" ? "selected" : ""}>Fichier .srt séparé</option>
          </select>
        </div>
      </div>

      <label class="switch-row">
        <input type="checkbox" id="dl-embed-metadata" ${embedMetaDef ? "checked" : ""} />
        <span>Intégrer la pochette &amp; les métadonnées (titre, artiste, chapitres)</span>
      </label>

      <div class="clip-box">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;">
          <span style="font-size:12.5px;font-weight:600;">Découpage</span>
          <div class="segmented" role="group">
            <button type="button" class="seg-btn active" id="btn-clip-full">Vidéo complète</button>
            <button type="button" class="seg-btn" id="btn-clip-partial">Vidéo partielle</button>
          </div>
        </div>
        <div class="clip-inputs hidden" id="dl-clip-inputs">
          <div class="field">
            <label for="dl-clip-start">Début (HH:MM:SS)</label>
            <input type="text" id="dl-clip-start" value="00:00:00" placeholder="00:00:00" />
          </div>
          <div class="field">
            <label for="dl-clip-end">Fin (HH:MM:SS)</label>
            <input type="text" id="dl-clip-end" value="${escapeHtml(endPrefill)}" placeholder="00:02:30" />
          </div>
        </div>
      </div>

      ${subs.length ? `
        <div class="field hidden" id="dl-sub-lang-wrap">
          <label for="dl-sub-lang">Langue des sous-titres</label>
          <select id="dl-sub-lang">
            ${subs.map((s) => `<option value="${escapeHtml(s.lang)}">${escapeHtml(s.label)}</option>`).join("")}
          </select>
        </div>
      ` : ""}

      ${rawFormats.length ? `
        <div>
          <button class="btn btn-ghost btn-sm" id="btn-toggle-tech">Détails techniques (${rawFormats.length} flux)</button>
          <div class="tech-table-wrap hidden" id="tech-table-wrap" style="margin-top:8px;">
            <table class="tech-table">
              <thead>
                <tr><th>Choix</th><th>ID</th><th>Type</th><th>Résolution</th><th>FPS</th><th>Codecs</th><th>Débit</th><th>Taille</th></tr>
              </thead>
              <tbody>
                ${rawFormats.map((r) => `
                  <tr>
                    <td><input type="radio" name="expert-fmt" value="${escapeHtml(r.format_id)}" /></td>
                    <td><code>${escapeHtml(r.format_id)}</code></td>
                    <td>${escapeHtml(r.kind)}</td>
                    <td>${escapeHtml(r.resolution)}</td>
                    <td>${escapeHtml(r.fps || "—")}</td>
                    <td>${escapeHtml([r.vcodec, r.acodec].filter(Boolean).join(" / "))}</td>
                    <td>${r.tbr ? r.tbr + " kbps" : "—"}</td>
                    <td>${r.filesize ? formatBytes(r.filesize) : "—"}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
      ` : ""}

      <div class="field-actions">
        <button class="btn btn-ghost" id="modal-cancel-btn">Annuler</button>
        <button class="btn btn-primary" id="modal-start-dl">Lancer le téléchargement</button>
      </div>
    `
  );

  $("modal-cancel-btn").onclick = closeModal;
  const fmtSel = $("dl-format-sel");
  const qualSel = $("dl-quality-sel");
  const qualLabel = $("dl-quality-label");
  const subModeSel = $("dl-sub-mode");
  const embedMetaChk = $("dl-embed-metadata");
  const presetSel = $("dl-preset-sel");
  let isPartialClip = false;

  const btnClipFull = $("btn-clip-full");
  const btnClipPartial = $("btn-clip-partial");
  const clipInputs = $("dl-clip-inputs");
  btnClipFull.onclick = () => {
    isPartialClip = false;
    btnClipFull.classList.add("active");
    btnClipPartial.classList.remove("active");
    clipInputs.classList.add("hidden");
  };
  btnClipPartial.onclick = () => {
    isPartialClip = true;
    btnClipPartial.classList.add("active");
    btnClipFull.classList.remove("active");
    clipInputs.classList.remove("hidden");
  };

  const syncModalFormatUI = (preferredQual = "best") => {
    const isAudio = AUDIO_FORMATS.has(String(fmtSel.value || "").toLowerCase());
    populateQualitySelect(qualSel, fmtSel.value, qualities, preferredQual);
    if (qualLabel) qualLabel.textContent = isAudio ? "Qualité audio" : "Qualité vidéo";
    if (subModeSel) {
      subModeSel.disabled = isAudio || !subs.length;
      if (isAudio) {
        subModeSel.value = "none";
        if ($("dl-sub-lang-wrap")) $("dl-sub-lang-wrap").classList.add("hidden");
      }
    }
  };
  syncModalFormatUI(qualDef);
  fmtSel.onchange = () => syncModalFormatUI("best");

  if (presetSel) {
    presetSel.onchange = () => {
      const chosen = presets.find((p) => p.id === presetSel.value);
      if (!chosen) return;
      fmtSel.value = chosen.format;
      syncModalFormatUI(chosen.quality || "best");
      if (subModeSel && !subModeSel.disabled) {
        subModeSel.value = chosen.subtitle_mode || "none";
        if ($("dl-sub-lang-wrap")) {
          $("dl-sub-lang-wrap").classList.toggle("hidden", subModeSel.value === "none");
        }
      }
      if (embedMetaChk) embedMetaChk.checked = Boolean(chosen.embed_metadata);
    };
  }

  if (subModeSel && $("dl-sub-lang-wrap")) {
    $("dl-sub-lang-wrap").classList.toggle("hidden", subModeSel.value === "none" || subModeSel.disabled);
    subModeSel.onchange = () => {
      $("dl-sub-lang-wrap").classList.toggle("hidden", subModeSel.value === "none");
    };
  }
  const techBtn = $("btn-toggle-tech");
  if (techBtn) {
    techBtn.onclick = () => $("tech-table-wrap").classList.toggle("hidden");
  }
  const plBtn = $("btn-load-playlist");
  if (plBtn) {
    plBtn.onclick = async () => {
      openModal("Chargement de la playlist…", `<div class="alert">Extraction des éléments de la playlist…</div>`);
      try {
        const pl = await api("/api/picker/playlist", {
          method: "POST",
          body: JSON.stringify({
            url: data.has_playlist_url,
            page_url: data.page_url,
            client_id: data.client_id || (appState.capture ? appState.capture.client_id : null),
            tab_id: data.tab_id,
          }),
        });
        renderResolveModal(pl);
      } catch (err) {
        openModal("Erreur playlist", `<div class="alert alert-danger">${escapeHtml(err.message)}</div>`);
      }
    };
  }

  $("modal-start-dl").onclick = async () => {
    const checkedExpert = document.querySelector('input[name="expert-fmt"]:checked');
    const expertSpec = checkedExpert ? checkedExpert.value : null;

    let clipStart = null;
    let clipEnd = null;
    if (isPartialClip) {
      const startRaw = $("dl-clip-start") ? $("dl-clip-start").value.trim() : "";
      const endRaw = $("dl-clip-end") ? $("dl-clip-end").value.trim() : "";
      const sSec = parseHmsSeconds(startRaw);
      const eSec = parseHmsSeconds(endRaw);
      if (Number.isNaN(sSec)) {
        toast("Heure de début invalide (format HH:MM:SS).", "error");
        return;
      }
      if (Number.isNaN(eSec)) {
        toast("Heure de fin invalide (format HH:MM:SS).", "error");
        return;
      }
      const effStart = sSec === null ? 0 : sSec;
      if (eSec !== null && eSec <= effStart) {
        toast("L'heure de fin doit être strictement supérieure à l'heure de début.", "error");
        return;
      }
      clipStart = startRaw || (eSec !== null ? "00:00:00" : null);
      clipEnd = endRaw || null;
    }

    const finalTitle = $("dl-title-input").value.trim() || initialTitle;
    const titleCustomized = finalTitle !== initialTitle;

    try {
      await api("/api/downloads", {
        method: "POST",
        body: JSON.stringify({
          url: data.url,
          page_url: data.page_url || data.url,
          title: finalTitle,
          title_customized: titleCustomized,
          format: $("dl-format-sel").value,
          quality: $("dl-quality-sel").value,
          format_spec: expertSpec,
          playlist_item: data.playlist_item || null,
          subtitle_mode: subModeSel ? subModeSel.value : "none",
          subtitle_lang: $("dl-sub-lang") ? $("dl-sub-lang").value : null,
          embed_metadata: embedMetaChk ? Boolean(embedMetaChk.checked) : false,
          clip_start: clipStart,
          clip_end: clipEnd,
          thumbnail: data.thumbnail,
          client_id: data.client_id || (appState.capture ? appState.capture.client_id : null),
          tab_id: data.tab_id ?? (appState.capture ? appState.capture.tab_id : null),
          use_cookies: data.use_cookies !== false,
          headers: data.resolved_referer ? { Referer: data.resolved_referer } : {},
          source: data.source || "picker",
        }),
      });
      toast("Téléchargement ajouté à la file.", "success");
      closeModal();
      switchTab("queue");
      await refreshDownloads();
    } catch (err) {
      toast(err.message, "error");
    }
  };
}

function openBatchModal() {
  const items = Array.from(appState.selectedZones.values());
  if (!items.length) return;
  openModal(
    `Téléchargement groupé (${items.length} vidéos)`,
    `
      <div class="grid-3">
        <div class="field">
          <label>Format</label>
          <select id="batch-format">
            <option value="mp4">MP4 (vidéo)</option>
            <option value="mkv">MKV (vidéo)</option>
            <option value="m4a">M4A (audio)</option>
            <option value="mp3">MP3 (audio)</option>
          </select>
        </div>
        <div class="field">
          <label>Qualité</label>
          <select id="batch-quality">
            <option value="best">Meilleure disponible</option>
            <option value="2160">2160p</option>
            <option value="1080">1080p</option>
            <option value="720">720p</option>
            <option value="480">480p</option>
          </select>
        </div>
        <div class="field">
          <label>Sous-titres</label>
          <select id="batch-subs">
            <option value="none">Aucun</option>
            <option value="embed">Intégrés</option>
            <option value="srt">.srt</option>
          </select>
        </div>
      </div>
      <div class="playlist-list">
        ${items.map((it) => `<div class="playlist-row"><span class="pl-title">${escapeHtml(it.title || it.url)}</span></div>`).join("")}
      </div>
      <div class="field-actions">
        <button class="btn btn-primary" id="btn-batch-confirm">Lancer les ${items.length} téléchargements</button>
      </div>
    `
  );
  const batchFmtSel = $("batch-format");
  const batchQualSel = $("batch-quality");
  populateQualitySelect(batchQualSel, batchFmtSel.value, DEFAULT_VIDEO_QUALITIES, "best");
  batchFmtSel.onchange = () => populateQualitySelect(batchQualSel, batchFmtSel.value, DEFAULT_VIDEO_QUALITIES, "best");
  $("btn-batch-confirm").onclick = async () => {
    await api("/api/downloads/batch", {
      method: "POST",
      body: JSON.stringify({
        items: items.map((it) => ({
          ...it,
          format: $("batch-format").value,
          quality: $("batch-quality").value,
          subtitle_mode: $("batch-subs").value,
          source: "batch",
        })),
      }),
    });
    appState.selectedZones.clear();
    renderBatchBar();
    renderCapture();
    toast(`${items.length} vidéo(s) ajoutée(s) à la file.`, "success");
    closeModal();
    switchTab("queue");
    await refreshDownloads();
  };
}

async function refreshTabs() {
  if (!appState.extension || !appState.extension.connected) return;
  try {
    const res = await api("/api/browser/tabs");
    appState.tabs = res.tabs || [];
    if (res.clients) {
      appState.clients = res.clients;
      appState.extension = {
        ...appState.extension,
        connected: res.clients.length > 0,
        count: res.clients.length,
        clients: res.clients,
      };
      renderStatus();
    }
    renderTabsSelect();
  } catch {
    // ignore
  }
}

async function captureTab(tabKeyOverride = null) {
  if (!appState.extension || !appState.extension.connected) {
    toast("Connecte d'abord l'extension Chrome/Edge.", "error");
    return;
  }
  const btn = $("btn-refresh-capture");
  btn.disabled = true;
  btn.textContent = "Capture…";
  document.querySelectorAll(".btn-scroll").forEach((b) => { b.disabled = true; });
  try {
    await refreshTabs();
    const targetKey = tabKeyOverride ?? ($("tab-select").value || appState.selectedTabKey || "auto");
    const parsed = parseTabKey(targetKey);
    const body = parsed ? { client_id: parsed.client_id, tab_id: parsed.tab_id } : {};
    const res = await api("/api/browser/capture", {
      method: "POST",
      body: JSON.stringify(body),
    });
    appState.capture = res.capture;
    renderCapture();
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Rafraîchir l'aperçu";
    document.querySelectorAll(".btn-scroll").forEach((b) => { b.disabled = false; });
  }
}

async function scrollBrowserTab(direction) {
  if (!appState.extension || !appState.extension.connected) {
    toast("Connecte d'abord l'extension Chrome/Edge.", "error");
    return;
  }
  if (!appState.capture || appState.capture.tab_id == null) {
    await captureTab();
    return;
  }
  const refreshBtn = $("btn-refresh-capture");
  refreshBtn.disabled = true;
  document.querySelectorAll(".btn-scroll").forEach((b) => { b.disabled = true; });
  try {
    const res = await api("/api/browser/scroll", {
      method: "POST",
      body: JSON.stringify({
        client_id: appState.capture.client_id || null,
        tab_id: appState.capture.tab_id,
        direction,
      }),
    });
    appState.capture = res.capture;
    renderCapture();
  } catch (err) {
    toast(err.message, "error");
  } finally {
    refreshBtn.disabled = false;
    document.querySelectorAll(".btn-scroll").forEach((b) => { b.disabled = false; });
  }
}

async function resolveZone(zone) {
  const retry = () => resolveZone(zone);
  openModal("Analyse en cours…", `<div class="alert">Vérification des formats et qualités disponibles…</div>`);
  try {
    const res = await api("/api/picker/resolve", {
      method: "POST",
      body: JSON.stringify({
        client_id: appState.capture ? appState.capture.client_id : null,
        tab_id: appState.capture ? appState.capture.tab_id : null,
        zone,
        page_url: appState.capture ? appState.capture.url : undefined,
      }),
    });
    renderResolveModal(res, retry);
  } catch (err) {
    openModal("Erreur", `<div class="alert alert-danger">${escapeHtml(err.message)}</div>`);
  }
}

async function resolveFreePoint(normX, normY) {
  const ripple = $("click-ripple");
  ripple.style.left = `${normX * 100}%`;
  ripple.style.top = `${normY * 100}%`;
  ripple.classList.remove("hidden");

  const retry = () => resolveFreePoint(normX, normY);
  openModal("Inspection du point cliqué…", `<div class="alert">Recherche d'une vidéo sous ce point et analyse des formats…</div>`);
  try {
    const res = await api("/api/picker/resolve", {
      method: "POST",
      body: JSON.stringify({
        client_id: appState.capture ? appState.capture.client_id : null,
        tab_id: appState.capture ? appState.capture.tab_id : null,
        norm_x: normX,
        norm_y: normY,
        page_url: appState.capture ? appState.capture.url : undefined,
      }),
    });
    renderResolveModal(res, retry);
  } catch (err) {
    openModal("Erreur", `<div class="alert alert-danger">${escapeHtml(err.message)}</div>`);
  } finally {
    ripple.classList.add("hidden");
  }
}

async function refreshDownloads() {
  const res = await api("/api/downloads");
  appState.downloads = res.items || [];
  trackDownloadTransitions(appState.downloads);
  renderDownloads();
  renderStatus();
}

async function loadPairingToken() {
  try {
    const res = await api("/api/pairing/token");
    $("pairing-token-input").value = res.token || "";
  } catch {
    // ignore
  }
}

async function bootstrap() {
  const data = await api("/api/bootstrap");
  appState.settings = data.settings || appState.settings;
  appState.presets = data.presets || [];
  appState.defaultPreset = data.default_preset || null;
  appState.downloads = data.downloads || [];
  appState.prevDownloadStatus = new Map(appState.downloads.map((d) => [d.id, d.status]));
  appState.extension = data.extension || { connected: false };
  appState.extensionDir = data.extension_dir || "";
  appState.ffmpeg = data.ffmpeg || { available: false };
  appState.ytdlpVersion = data.ytdlp_version || "";
  appState.capture = data.latest_capture || null;

  renderPrivacy();
  renderStatus();
  renderDownloads();
  renderCapture();
  renderPresetsList();
  populateSettingsForm();
  await loadPairingToken();
  if (appState.extension.connected) {
    await refreshTabs();
  }
}

function connectWs() {
  const ws = new WebSocket(`ws://${location.host}/ws/ui`);
  appState.ws = ws;
  ws.onmessage = async (ev) => {
    let msg = null;
    try { msg = JSON.parse(ev.data); } catch { return; }
    if (!msg) return;
    if (msg.type === "downloads_updated") {
      appState.downloads = (msg.payload && msg.payload.items) || [];
      trackDownloadTransitions(appState.downloads);
      renderDownloads();
      renderStatus();
    } else if (msg.type === "extension_status") {
      appState.extension = msg.payload || { connected: false };
      renderStatus();
      if (appState.extension.connected) {
        await refreshTabs();
      }
    } else if (msg.type === "tabs_changed") {
      await refreshTabs();
      if (msg.payload && typeof msg.payload.requestCaptureTabId === "number") {
        switchTab("picker");
        const cid = msg.payload.requestCaptureClientId || msg.payload.client_id;
        const key = cid ? `${cid}:${msg.payload.requestCaptureTabId}` : "auto";
        appState.selectedTabKey = key;
        renderTabsSelect();
        await captureTab(key);
      }
    } else if (msg.type === "settings_updated") {
      appState.settings = (msg.payload && msg.payload.settings) || appState.settings;
      renderPrivacy();
    } else if (msg.type === "presets_updated") {
      appState.presets = (msg.payload && msg.payload.presets) || appState.presets;
      appState.defaultPreset = (msg.payload && msg.payload.default_preset) || null;
      renderPresetsList();
    } else if (msg.type === "open_resolve_loading") {
      openModal("Analyse en cours…", `<div class="alert">Analyse depuis Chrome : ${escapeHtml((msg.payload && msg.payload.title) || "")}…</div>`);
    } else if (msg.type === "open_resolve_modal") {
      if (msg.payload) renderResolveModal(msg.payload);
    } else if (msg.type === "context_menu_toast") {
      if (msg.payload && msg.payload.message) {
        toast(msg.payload.message, msg.payload.kind || "info");
      }
    } else if (msg.type === "purged") {
      appState.capture = null;
      appState.selectedZones.clear();
      renderCapture();
      renderBatchBar();
    }
  };
  ws.onclose = () => {
    setTimeout(connectWs, 2000);
  };
}

function wireEvents() {
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  $("btn-modal-close").addEventListener("click", closeModal);
  $("resolve-modal").addEventListener("click", (e) => {
    if (e.target.id === "resolve-modal") closeModal();
  });

  $("btn-refresh-capture").addEventListener("click", () => captureTab());
  $("btn-empty-capture").addEventListener("click", () => captureTab());
  $("btn-empty-ext").addEventListener("click", () => switchTab("extension"));
  if ($("btn-scroll-top")) $("btn-scroll-top").addEventListener("click", () => scrollBrowserTab("top"));
  if ($("btn-scroll-up")) $("btn-scroll-up").addEventListener("click", () => scrollBrowserTab("up"));
  if ($("btn-scroll-down")) $("btn-scroll-down").addEventListener("click", () => scrollBrowserTab("down"));

  $("tab-select").addEventListener("change", (e) => {
    const key = e.target.value || "auto";
    appState.selectedTabKey = key;
    captureTab(key);
  });

  $("btn-multiselect-toggle").addEventListener("click", (e) => {
    appState.multiSelect = !appState.multiSelect;
    e.currentTarget.classList.toggle("active", appState.multiSelect);
    toast(appState.multiSelect ? "Mode sélection multiple activé." : "Mode sélection simple.");
  });

  $("btn-toggle-manual-url").addEventListener("click", () => {
    $("manual-url-form").classList.toggle("hidden");
  });

  $("btn-paste-url").addEventListener("click", async () => {
    try {
      $("manual-url-input").value = (await navigator.clipboard.readText()).trim();
    } catch {
      toast("Presse-papiers inaccessible.", "error");
    }
  });

  $("manual-url-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const url = $("manual-url-input").value.trim();
    if (!url) return;
    openModal("Analyse en cours…", `<div class="alert">Extraction des formats pour cette URL…</div>`);
    try {
      const parsed = parseTabKey(appState.selectedTabKey);
      const res = await api("/api/analyze/url", {
        method: "POST",
        body: JSON.stringify({
          url,
          client_id: parsed ? parsed.client_id : (appState.capture ? appState.capture.client_id : null),
          tab_id: parsed ? parsed.tab_id : (appState.capture ? appState.capture.tab_id : null),
        }),
      });
      renderResolveModal(res);
    } catch (err) {
      openModal("Erreur", `<div class="alert alert-danger">${escapeHtml(err.message)}</div>`);
    }
  });

  // Click on zone boxes or free-click on screenshot
  $("viewport-stage").addEventListener("click", (e) => {
    const zoneEl = e.target.closest(".zone-box");
    if (zoneEl && appState.capture) {
      e.stopPropagation();
      const zone = (appState.capture.zones || [])[Number(zoneEl.dataset.zoneIdx)];
      if (!zone) return;
      if (appState.multiSelect || e.ctrlKey) {
        const zKey = `${appState.capture.client_id || "default"}|${zone.url}`;
        if (appState.selectedZones.has(zKey)) {
          appState.selectedZones.delete(zKey);
        } else {
          appState.selectedZones.set(zKey, {
            url: zone.url,
            page_url: zone.page_url || appState.capture.url,
            title: zone.title || "Vidéo",
            client_id: appState.capture.client_id || "default",
            tab_id: appState.capture.tab_id,
          });
        }
        renderCapture();
        renderBatchBar();
      } else {
        resolveZone(zone);
      }
      return;
    }

    const img = $("viewport-img");
    const rect = img.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const normX = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    const normY = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
    resolveFreePoint(normX, normY);
  });

  $("btn-batch-clear").addEventListener("click", () => {
    appState.selectedZones.clear();
    renderBatchBar();
    renderCapture();
  });
  $("btn-batch-open").addEventListener("click", openBatchModal);

  // Privacy controls
  $("btn-discreet").addEventListener("click", async () => {
    const next = !appState.settings.discreet_mode;
    const res = await api("/api/privacy/discreet", { method: "POST", body: JSON.stringify({ enabled: next }) });
    appState.settings = res.settings;
    renderPrivacy();
    toast(next ? "Mode discret activé (RAM uniquement)." : "Mode discret désactivé.", "info");
  });

  $("btn-purge-all").addEventListener("click", async () => {
    await api("/api/privacy/purge", { method: "POST" });
    toast("Historique, captures et cookies effacés (RAM + VACUUM).", "success");
  });

  // Extension pairing
  $("btn-copy-token").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("pairing-token-input").value);
      toast("Jeton copié ! Colle-le dans la popup de l'extension.", "success");
    } catch {
      $("pairing-token-input").select();
      document.execCommand("copy");
      toast("Jeton copié !", "success");
    }
  });
  $("btn-rotate-token").addEventListener("click", async () => {
    const res = await api("/api/pairing/rotate", { method: "POST" });
    $("pairing-token-input").value = res.token || "";
    toast("Nouveau jeton généré. Mets-le à jour dans l'extension.", "success");
  });
  $("btn-open-ext-folder").addEventListener("click", () => api("/api/open-extension-folder", { method: "POST" }));
  $("btn-open-downloads").addEventListener("click", () => api("/api/open-folder", { method: "POST" }));
  $("btn-queue-folder").addEventListener("click", () => api("/api/open-folder", { method: "POST" }));

  $("btn-clear-history").addEventListener("click", async () => {
    await api("/api/downloads/clear-history", { method: "POST" });
    toast("Historique des terminés effacé.");
  });

/* Dark-themed local Folder Picker */
const folderPickerState = {
  currentPath: "",
  parentPath: null,
};

function closeFolderPicker() {
  $("folder-modal").classList.add("hidden");
  $("folder-new-row").classList.add("hidden");
}

function renderFolderSidebar(roots) {
  const placesEl = $("folder-places");
  placesEl.innerHTML = (roots.places || [])
    .map(
      (p) => `
        <button class="folder-nav-btn" data-fs-path="${escapeHtml(p.path)}">
          <span>${escapeHtml(p.name)}</span>
        </button>
      `
    )
    .join("");

  const drivesEl = $("folder-drives");
  drivesEl.innerHTML = (roots.drives || [])
    .map(
      (d) => `
        <button class="folder-nav-btn" data-fs-path="${escapeHtml(d.path)}">
          <span>${escapeHtml(d.name)}</span>
          ${d.free_bytes ? `<span class="drive-meta">${escapeHtml(formatBytes(d.free_bytes))} libres</span>` : ""}
        </button>
      `
    )
    .join("");
}

async function loadFolderDirectory(path) {
  const listEl = $("folder-list");
  listEl.innerHTML = `<div class="hint-inline" style="padding:12px;">Chargement…</div>`;
  try {
    const query = path ? `?path=${encodeURIComponent(path)}` : "";
    const data = await api(`/api/fs/list${query}`);
    folderPickerState.currentPath = data.current_path;
    folderPickerState.parentPath = data.parent_path;

    $("folder-current-path").textContent = data.current_path;
    $("folder-free-space").textContent = data.free_bytes ? `${formatBytes(data.free_bytes)} disponibles sur ce disque` : "";
    $("btn-folder-up").disabled = !data.parent_path;

    const crumbs = data.breadcrumbs || [];
    $("folder-breadcrumbs").innerHTML = crumbs
      .map((c, i) => {
        const sep = i > 0 ? `<span class="crumb-sep">›</span>` : "";
        return `${sep}<button class="crumb-btn" data-fs-path="${escapeHtml(c.path)}">${escapeHtml(c.name)}</button>`;
      })
      .join("");

    const folders = data.folders || [];
    if (!folders.length) {
      listEl.innerHTML = `<div class="hint-inline" style="padding:12px;grid-column:1/-1;">Aucun sous-dossier ici. Tu peux choisir ce dossier ou en créer un nouveau.</div>`;
    } else {
      listEl.innerHTML = folders
        .map(
          (f) => `
            <button class="folder-item" data-fs-path="${escapeHtml(f.path)}" title="${escapeHtml(f.name)}">
              <span class="folder-item-icon">📁</span>
              <span class="folder-item-name">${escapeHtml(f.name)}</span>
            </button>
          `
        )
        .join("");
    }

    document.querySelectorAll("#folder-modal .folder-nav-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.fsPath.toLowerCase() === data.current_path.toLowerCase());
    });
  } catch (err) {
    listEl.innerHTML = `<div class="alert alert-danger" style="grid-column:1/-1;">${escapeHtml(err.message)}</div>`;
  }
}

async function openFolderPicker(initialPath) {
  $("folder-modal").classList.remove("hidden");
  $("folder-new-row").classList.add("hidden");
  try {
    const roots = await api("/api/fs/roots");
    renderFolderSidebar(roots);
  } catch (err) {
    toast(err.message, "error");
  }
  await loadFolderDirectory(initialPath || appState.settings.download_dir || "");
}

  // Settings
  $("setting-default-format").addEventListener("change", (e) => {
    populateQualitySelect($("setting-default-quality"), e.target.value, DEFAULT_VIDEO_QUALITIES, "best");
  });
  $("btn-browse-dir").addEventListener("click", () => {
    openFolderPicker($("setting-download-dir").value.trim());
  });
  $("btn-folder-close").addEventListener("click", closeFolderPicker);
  $("btn-folder-cancel").addEventListener("click", closeFolderPicker);
  $("folder-modal").addEventListener("click", (e) => {
    if (e.target.id === "folder-modal") closeFolderPicker();
    const navBtn = e.target.closest("[data-fs-path]");
    if (navBtn) loadFolderDirectory(navBtn.dataset.fsPath);
  });
  $("btn-folder-up").addEventListener("click", () => {
    if (folderPickerState.parentPath) loadFolderDirectory(folderPickerState.parentPath);
  });
  $("btn-folder-select").addEventListener("click", () => {
    if (folderPickerState.currentPath) {
      $("setting-download-dir").value = folderPickerState.currentPath;
      toast("Dossier sélectionné — pense à cliquer sur Enregistrer.", "info");
    }
    closeFolderPicker();
  });
  $("btn-folder-native").addEventListener("click", async () => {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.choose_folder) {
      const picked = await window.pywebview.api.choose_folder();
      if (picked) {
        $("setting-download-dir").value = picked;
        closeFolderPicker();
      }
    } else {
      toast("Dialogue Windows indisponible en mode navigateur.");
    }
  });
  $("btn-folder-new-toggle").addEventListener("click", () => {
    $("folder-new-row").classList.toggle("hidden");
    if (!$("folder-new-row").classList.contains("hidden")) {
      $("folder-new-input").value = "";
      $("folder-new-input").focus();
    }
  });
  $("btn-folder-new-cancel").addEventListener("click", () => $("folder-new-row").classList.add("hidden"));
  $("btn-folder-new-create").addEventListener("click", async () => {
    const name = $("folder-new-input").value.trim();
    if (!name || !folderPickerState.currentPath) return;
    try {
      const res = await api("/api/fs/mkdir", {
        method: "POST",
        body: JSON.stringify({ parent_path: folderPickerState.currentPath, name }),
      });
      $("folder-new-row").classList.add("hidden");
      toast(`Dossier créé : ${res.name}`, "success");
      await loadFolderDirectory(res.path);
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("folder-new-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      $("btn-folder-new-create").click();
    }
  });
  $("btn-save-settings").addEventListener("click", async () => {
    try {
      const rateLimitRaw = $("setting-rate-limit") ? Number($("setting-rate-limit").value) : 0;
      const rateLimit = Number.isFinite(rateLimitRaw) && rateLimitRaw >= 0 ? rateLimitRaw : 0;
      const res = await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify({
          download_dir: $("setting-download-dir").value.trim(),
          default_format: $("setting-default-format").value,
          default_quality: $("setting-default-quality").value,
          max_concurrent: Number($("setting-max-concurrent").value),
          rate_limit_mbps: rateLimit,
          organize_by_site: $("setting-organize-site").checked,
          auto_capture_on_focus: $("setting-auto-capture").checked,
          close_to_tray: $("setting-close-tray").checked,
        }),
      });
      appState.settings = res.settings;
      toast("Paramètres enregistrés.", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Presets management
  if ($("btn-preset-new")) {
    $("btn-preset-new").addEventListener("click", () => openPresetForm(null));
  }
  if ($("btn-preset-cancel")) {
    $("btn-preset-cancel").addEventListener("click", closePresetForm);
  }
  if ($("preset-format")) {
    $("preset-format").addEventListener("change", (e) => {
      const fmt = e.target.value;
      const isAudio = AUDIO_FORMATS.has(fmt);
      populateQualitySelect($("preset-quality"), fmt, DEFAULT_VIDEO_QUALITIES, isAudio ? "320" : "1080");
      $("preset-sub-mode").disabled = isAudio;
      if (isAudio) $("preset-sub-mode").value = "none";
    });
  }
  if ($("preset-form")) {
    $("preset-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const editId = $("preset-edit-id").value.trim();
      const subMode = $("preset-sub-mode").disabled ? "none" : $("preset-sub-mode").value;
      const body = {
        name: $("preset-name").value.trim(),
        format: $("preset-format").value,
        quality: $("preset-quality").value,
        subtitle_mode: subMode,
        subtitle_lang: subMode === "none" ? null : "fr",
        embed_metadata: Boolean($("preset-embed-meta").checked),
      };
      try {
        const res = editId
          ? await api(`/api/presets/${encodeURIComponent(editId)}`, { method: "PUT", body: JSON.stringify(body) })
          : await api("/api/presets", { method: "POST", body: JSON.stringify(body) });
        appState.presets = res.presets || [];
        appState.defaultPreset = res.default_preset || null;
        renderPresetsList();
        closePresetForm();
        toast(editId ? "Préréglage mis à jour." : "Préréglage créé.", "success");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }
  if ($("presets-list")) {
    $("presets-list").addEventListener("click", async (e) => {
      const btn = e.target.closest("button[data-preset-action]");
      if (!btn) return;
      const action = btn.dataset.presetAction;
      const pid = btn.dataset.presetId;
      try {
        if (action === "default") {
          const res = await api(`/api/presets/${encodeURIComponent(pid)}/default`, { method: "POST" });
          appState.settings = res.settings || appState.settings;
          appState.presets = res.presets || [];
          appState.defaultPreset = res.default_preset || null;
          renderPresetsList();
          toast("Préréglage par défaut mis à jour.", "success");
        } else if (action === "edit") {
          const target = (appState.presets || []).find((p) => p.id === pid);
          if (target) openPresetForm(target);
        } else if (action === "delete") {
          const res = await api(`/api/presets/${encodeURIComponent(pid)}`, { method: "DELETE" });
          appState.presets = res.presets || [];
          appState.defaultPreset = res.default_preset || null;
          renderPresetsList();
          toast("Préréglage supprimé.", "info");
        }
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  $("btn-ytdlp-check").addEventListener("click", async () => {
    $("ytdlp-status-msg").textContent = "Vérification en cours…";
    const res = await api("/api/ytdlp/check", { method: "POST" });
    if (res.ok) {
      $("ytdlp-status-msg").textContent = res.update_available
        ? `Mise à jour disponible : ${res.current} → ${res.latest}`
        : `Déjà à jour (v${res.current}).`;
    } else {
      $("ytdlp-status-msg").textContent = `Erreur : ${res.error}`;
    }
  });
  $("btn-ytdlp-update").addEventListener("click", async () => {
    $("ytdlp-status-msg").textContent = "Mise à jour de yt-dlp en cours…";
    const res = await api("/api/ytdlp/update", { method: "POST" });
    $("ytdlp-status-msg").textContent = res.ok ? res.message : `Erreur : ${res.error}`;
    if (res.after) $("ytdlp-version").textContent = res.after;
  });

  // Download actions delegation
  document.body.addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-action]");
    if (!btn) return;
    const action = btn.dataset.action;
    const id = btn.dataset.id;
    try {
      if (action === "cancel-dl") await api(`/api/downloads/${id}/cancel`, { method: "POST" });
      else if (action === "retry-dl") { await api(`/api/downloads/${id}/retry`, { method: "POST" }); switchTab("queue"); }
      else if (action === "del-dl") await api(`/api/downloads/${id}`, { method: "DELETE" });
      else if (action === "open-dl") await api(`/api/downloads/${id}/open`, { method: "POST" });
      else if (action === "reveal-dl") await api(`/api/downloads/${id}/reveal`, { method: "POST" });
      await refreshDownloads();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Auto-capture when returning focus to WebAspi window (debounced 3s)
  window.addEventListener("focus", () => {
    if (!appState.settings.auto_capture_on_focus) return;
    if (!appState.extension || !appState.extension.connected) return;
    const now = Date.now();
    if (now - appState.lastFocusCaptureAt < 3000) return;
    appState.lastFocusCaptureAt = now;
    if (document.getElementById("tab-picker").classList.contains("active")) {
      captureTab(appState.selectedTabKey);
    }
  });
}

wireEvents();
establishUiSession()
  .then(bootstrap)
  .then(connectWs)
  .catch((err) => toast(err.message, "error"));
