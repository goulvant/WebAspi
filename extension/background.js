importScripts("browser-polyfill.js");

const api = globalThis.webaspiBrowser;
const HEALTH_URL = "http://127.0.0.1:47891/api/health";
const WS_URL = "ws://127.0.0.1:47891/ws/extension";
const MEDIA_EXT_RE = /\.(mp4|webm|mkv|mov|m4v|flv|m3u8|mpd)(\?|$|#)/i;
const IGNORE_EXT_RE = /\.(ts|m4s|m4f|jpg|jpeg|png|webp|gif|svg|css|js|woff2?|ico)(\?|$|#)/i;
const MEDIA_CT_RE = /(video\/(mp4|webm|x-matroska|quicktime|x-flv)|application\/(vnd\.apple\.mpegurl|x-mpegurl|dash\+xml)|audio\/(vnd\.apple\.mpegurl|x-mpegurl|mpegurl))/i;
const DRM_HINT_RE = /(widevine|playready|fairplay|drm\/license|getlicense|pssh|skd:\/\/)/i;

const tabStreams = new Map();
let ws = null;
let wsAuthenticated = false;
let lastReconnectToken = "";
let isConnecting = false;
let wsState = "disconnected"; // disconnected | connecting | connected | auth_error
let wsError = "";
let heartbeatTimer = null;
let reconnectTimer = null;
let reconnectDelay = 1500;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function guessStreamType(url, contentType = "") {
  const low = url.toLowerCase().split("?")[0];
  if (low.endsWith(".m3u8") || contentType.includes("mpegurl")) return "hls";
  if (low.endsWith(".mpd") || contentType.includes("dash+xml")) return "dash";
  if (low.endsWith(".mp4") || contentType.includes("video/mp4")) return "mp4";
  if (low.endsWith(".webm") || contentType.includes("video/webm")) return "webm";
  if (low.endsWith(".mkv")) return "mkv";
  if (low.endsWith(".mov")) return "mov";
  return "video";
}

function recordStream(tabId, entry) {
  if (tabId < 0 || !entry || !entry.url || !/^https?:\/\//i.test(entry.url)) return;
  if (IGNORE_EXT_RE.test(entry.url)) return;

  let map = tabStreams.get(tabId);
  if (!map) {
    map = new Map();
    tabStreams.set(tabId, map);
  }
  const key = entry.url.split("#")[0];
  const prev = map.get(key);
  map.set(key, {
    url: entry.url,
    stream_type: entry.stream_type || (prev && prev.stream_type) || guessStreamType(entry.url),
    size_bytes: entry.size_bytes || (prev && prev.size_bytes) || null,
    initiator: entry.initiator || (prev && prev.initiator) || "",
    drm_suspected: Boolean(entry.drm_suspected || DRM_HINT_RE.test(entry.url) || (prev && prev.drm_suspected)),
    detected_at: Date.now(),
  });
  if (map.size > 40) {
    map.delete(map.keys().next().value);
  }
  updateBadge(tabId);
}

function updateBadge(tabId) {
  const map = tabStreams.get(tabId);
  const count = map ? map.size : 0;
  api.action.setBadgeText({ tabId, text: count > 0 ? String(count) : "" });
  api.action.setBadgeBackgroundColor({ tabId, color: wsState === "connected" ? "#3b82f6" : "#64748b" });
}

function flashBadge(tabId, text, color, durationMs = 2000) {
  if (typeof tabId !== "number" || tabId < 0) return;
  try {
    api.action.setBadgeText({ tabId, text });
    api.action.setBadgeBackgroundColor({ tabId, color });
    setTimeout(() => {
      updateBadge(tabId);
    }, durationMs);
  } catch {
    // ignore
  }
}

function registerContextMenus() {
  if (!api.contextMenus) return;
  try {
    api.contextMenus.removeAll(() => {
      void api.runtime.lastError;
      const contexts = ["page", "link", "video", "image", "frame"];
      api.contextMenus.create({
        id: "webaspi_root",
        title: "WebAspi",
        contexts,
      });
      api.contextMenus.create({
        id: "webaspi_quick_dl",
        parentId: "webaspi_root",
        title: "Télécharger avec WebAspi (préréglage par défaut)",
        contexts,
      });
      api.contextMenus.create({
        id: "webaspi_pick_quality",
        parentId: "webaspi_root",
        title: "Choisir la qualité dans WebAspi…",
        contexts,
      });
    });
  } catch {
    // ignore
  }
}

async function handleContextMenuClick(info, tab) {
  if (!info || !tab || typeof tab.id !== "number") return;
  if (info.menuItemId !== "webaspi_quick_dl" && info.menuItemId !== "webaspi_pick_quality") return;

  const mode = info.menuItemId === "webaspi_quick_dl" ? "quick_download" : "open_modal";

  if (!ws || ws.readyState !== WebSocket.OPEN || wsState !== "connected") {
    await connectWebSocket(false);
    await sleep(450);
  }
  if (!ws || ws.readyState !== WebSocket.OPEN || wsState !== "connected") {
    flashBadge(tab.id, "!", "#ef4444", 2500);
    return;
  }

  let ctx = null;
  const injected = await ensureContentScript(tab.id);
  if (injected) {
    try {
      ctx = await api.tabs.sendMessage(tab.id, { type: "WEBASPI_RESOLVE_CONTEXT_TARGET" });
    } catch {
      ctx = null;
    }
  }

  const pageUrl = (ctx && ctx.page_url) || tab.url || "";
  const isHttp = (u) => typeof u === "string" && /^https?:\/\//i.test(u);
  let targetUrl = "";
  if (isHttp(info.linkUrl) && info.linkUrl.split("#")[0] !== pageUrl.split("#")[0]) {
    targetUrl = info.linkUrl;
  } else if (ctx && isHttp(ctx.url)) {
    targetUrl = ctx.url;
  } else if (isHttp(info.srcUrl)) {
    targetUrl = info.srcUrl;
  } else if (isHttp(tab.url)) {
    targetUrl = tab.url;
  }

  if (!targetUrl) {
    flashBadge(tab.id, "!", "#ef4444", 2500);
    return;
  }

  const streamMap = tabStreams.get(tab.id);
  const streams = streamMap
    ? Array.from(streamMap.values()).sort((a, b) => b.detected_at - a.detected_at)
    : [];
  const cookies = await getCookiesForUrl(targetUrl || pageUrl);
  const identity = await getOrCreateClientIdentity();

  try {
    ws.send(
      JSON.stringify({
        type: "context_menu_action",
        payload: {
          mode,
          client_id: identity.clientId,
          tab_id: tab.id,
          url: targetUrl,
          page_url: pageUrl || targetUrl,
          title: (ctx && ctx.title) || tab.title || "",
          media_src: (ctx && ctx.media_src) || "",
          cookies,
          streams,
        },
      })
    );
    flashBadge(tab.id, "✓", "#22c55e", 2000);
  } catch {
    flashBadge(tab.id, "!", "#ef4444", 2500);
  }
}

if (api.contextMenus && api.contextMenus.onClicked) {
  api.contextMenus.onClicked.addListener((info, tab) => {
    handleContextMenuClick(info, tab);
  });
}
if (api.runtime && api.runtime.onInstalled) {
  api.runtime.onInstalled.addListener(() => registerContextMenus());
}
if (api.runtime && api.runtime.onStartup) {
  api.runtime.onStartup.addListener(() => registerContextMenus());
}

api.webRequest.onHeadersReceived.addListener(
  (details) => {
    if (details.tabId < 0 || details.url.startsWith("http://127.0.0.1:47891")) return;
    const headers = details.responseHeaders || [];
    const ctHeader = headers.find((h) => h.name.toLowerCase() === "content-type");
    const clHeader = headers.find((h) => h.name.toLowerCase() === "content-length");
    const contentType = (ctHeader && ctHeader.value ? ctHeader.value : "").toLowerCase();
    const size = clHeader && clHeader.value ? parseInt(clHeader.value, 10) : null;

    if (!MEDIA_EXT_RE.test(details.url) && !MEDIA_CT_RE.test(contentType)) return;
    if (size && size < 35000 && !details.url.includes(".m3u8") && !details.url.includes(".mpd")) return;

    recordStream(details.tabId, {
      url: details.url,
      stream_type: guessStreamType(details.url, contentType),
      size_bytes: size,
      initiator: details.initiator || details.documentUrl || "",
      drm_suspected: DRM_HINT_RE.test(details.url),
    });
  },
  { urls: ["<all_urls>"] },
  ["responseHeaders"]
);

api.tabs.onRemoved.addListener((tabId) => {
  tabStreams.delete(tabId);
  notifyTabsChanged();
});

api.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (changeInfo.status === "loading" && changeInfo.url) {
    tabStreams.delete(tabId);
    updateBadge(tabId);
  }
  if (changeInfo.status === "complete" || changeInfo.title) {
    notifyTabsChanged();
  }
});

api.tabs.onCreated.addListener(() => notifyTabsChanged());

function notifyProfileFocused() {
  if (ws && ws.readyState === WebSocket.OPEN && wsState === "connected") {
    try {
      ws.send(JSON.stringify({ type: "profile_focused" }));
    } catch {
      // ignore
    }
  }
}

if (api.windows && api.windows.onFocusChanged) {
  api.windows.onFocusChanged.addListener((windowId) => {
    if (windowId !== api.windows.WINDOW_ID_NONE) {
      notifyProfileFocused();
    }
  });
}

if (api.tabs && api.tabs.onActivated) {
  api.tabs.onActivated.addListener(() => notifyProfileFocused());
}

function notifyTabsChanged() {
  if (ws && ws.readyState === WebSocket.OPEN && wsState === "connected") {
    try {
      ws.send(JSON.stringify({ type: "tabs_changed", payload: {} }));
    } catch {
      // ignore
    }
  }
}

async function getStoredToken() {
  const data = await api.storage.local.get("webaspi_token");
  return (data && data.webaspi_token ? String(data.webaspi_token) : "").trim();
}

async function getOrCreateClientIdentity() {
  const data = await api.storage.local.get(["webaspi_client_id", "webaspi_profile_name"]);
  let clientId = data && data.webaspi_client_id ? String(data.webaspi_client_id).trim() : "";
  if (!clientId) {
    clientId =
      typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
        ? crypto.randomUUID()
        : `c_${Date.now()}_${Math.random().toString(16).slice(2, 10)}`;
    await api.storage.local.set({ webaspi_client_id: clientId });
  }
  const profileName = data && data.webaspi_profile_name ? String(data.webaspi_profile_name).trim() : "";
  return { clientId, profileName };
}

function stopHeartbeat() {
  if (heartbeatTimer) {
    clearInterval(heartbeatTimer);
    heartbeatTimer = null;
  }
}

function scheduleReconnect(immediate = false) {
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  const delay = immediate ? 150 : reconnectDelay;
  reconnectDelay = immediate ? 1500 : Math.min(15000, Math.round(reconnectDelay * 1.6));
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    connectWebSocket();
  }, delay);
}

function detachAndCloseSocket(sock) {
  if (!sock) return;
  sock.onopen = null;
  sock.onmessage = null;
  sock.onerror = null;
  sock.onclose = null;
  try { sock.close(); } catch {}
}

function bytesToHex(bytes) {
  let out = "";
  for (let i = 0; i < bytes.length; i++) {
    out += bytes[i].toString(16).padStart(2, "0");
  }
  return out;
}

function generateNonceHex(byteLen = 32) {
  const buf = new Uint8Array(byteLen);
  crypto.getRandomValues(buf);
  return bytesToHex(buf);
}

async function computeHmacSha256Hex(secretStr, messageStr) {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw",
    enc.encode(secretStr),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sig = await crypto.subtle.sign("HMAC", key, enc.encode(messageStr));
  return bytesToHex(new Uint8Array(sig));
}

function constantTimeEqualHex(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const la = a.toLowerCase();
  const lb = b.toLowerCase();
  if (la.length !== lb.length || la.length === 0) return false;
  let diff = 0;
  for (let i = 0; i < la.length; i++) {
    diff |= la.charCodeAt(i) ^ lb.charCodeAt(i);
  }
  return diff === 0;
}

function hostMatchesDomain(host, domain) {
  const h = String(host || "").toLowerCase().replace(/\.$/, "");
  const d = String(domain || "").toLowerCase().replace(/\.$/, "");
  return Boolean(h && d && (h === d || h.endsWith(`.${d}`)));
}

async function isBridgeReachable() {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 1500);
  try {
    const res = await fetch(HEALTH_URL, {
      cache: "no-store",
      signal: controller.signal,
    });
    return Boolean(res && res.ok);
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

async function connectWebSocket(force = false) {
  if (isConnecting && !force) return;
  if (!force && wsState === "auth_error") return;
  if (!force && ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return;
  }
  isConnecting = true;
  try {
    const token = await getStoredToken();
    const identity = await getOrCreateClientIdentity();
    if (!token) {
      wsAuthenticated = false;
      wsState = "auth_error";
      wsError = "Jeton d'appairage manquant.";
      detachAndCloseSocket(ws);
      ws = null;
      return;
    }

    if (force) {
      wsAuthenticated = false;
      detachAndCloseSocket(ws);
      ws = null;
    } else if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      return;
    }

    // Avoid Chrome logging noisy WS ERR_CONNECTION_REFUSED when WebAspi is closed
    if (!(await isBridgeReachable())) {
      wsAuthenticated = false;
      wsState = "disconnected";
      wsError = "WebAspi fermé ou hors ligne.";
      scheduleReconnect(false);
      return;
    }

    if (ws && !force && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    detachAndCloseSocket(ws);
    ws = null;

    wsAuthenticated = false;
    wsState = "connecting";
    wsError = "";
    const clientNonce = generateNonceHex(32);
    let serverVerified = false;
    let socket = null;
    try {
      socket = new WebSocket(WS_URL);
      ws = socket;
    } catch (err) {
      wsState = "disconnected";
      wsError = String(err);
      scheduleReconnect(false);
      return;
    }

    // Step 1: Send ONLY a fresh random nonce (pairing token NEVER leaves the extension)
    socket.onopen = () => {
      if (ws !== socket) return;
      try {
        if (socket.readyState === WebSocket.OPEN) {
          socket.send(
            JSON.stringify({
              type: "hello",
              client_nonce: clientNonce,
            })
          );
        }
      } catch {
        // socket closed mid-handshake
      }
    };

    socket.onmessage = async (event) => {
      if (ws !== socket) return;
      let msg = null;
      try {
        msg = JSON.parse(event.data);
      } catch {
        return;
      }
      if (!msg || !msg.type) return;

      // Step 2: Verify server HMAC-SHA256 proof BEFORE sending any client proof or trusting RPCs
      if (msg.type === "challenge" && !serverVerified) {
        const serverNonce = typeof msg.server_nonce === "string" ? msg.server_nonce.trim() : "";
        const serverProof = typeof msg.server_proof === "string" ? msg.server_proof.trim() : "";
        if (!serverNonce || !serverProof) {
          wsAuthenticated = false;
          wsState = "auth_error";
          wsError = "Serveur local non authentifié (défi HMAC manquant).";
          detachAndCloseSocket(socket);
          ws = null;
          return;
        }
        try {
          const expectedServerProof = await computeHmacSha256Hex(
            token,
            `webaspi-server-v1|${clientNonce}|${serverNonce}`
          );
          if (!constantTimeEqualHex(serverProof, expectedServerProof)) {
            wsAuthenticated = false;
            wsState = "auth_error";
            wsError = "Serveur local non authentifié (jeton différent ou port 47891 occupé).";
            detachAndCloseSocket(socket);
            ws = null;
            return;
          }
          serverVerified = true;
          const clientProof = await computeHmacSha256Hex(
            token,
            `webaspi-client-v1|${clientNonce}|${serverNonce}|${identity.clientId}`
          );
          if (ws === socket && socket.readyState === WebSocket.OPEN) {
            socket.send(
              JSON.stringify({
                type: "auth_response",
                client_proof: clientProof,
                reconnect_token: lastReconnectToken || undefined,
                info: {
                  client_id: identity.clientId,
                  profile_name: identity.profileName,
                  browser: navigator.userAgent.includes("Edg/") ? "Edge" : "Chrome",
                  version: api.runtime.getManifest().version,
                },
              })
            );
          }
        } catch {
          wsAuthenticated = false;
          wsState = "auth_error";
          wsError = "Erreur cryptographique lors de l'authentification.";
          detachAndCloseSocket(socket);
          ws = null;
        }
        return;
      }

      if (msg.type === "auth_ok") {
        if (!serverVerified) {
          wsAuthenticated = false;
          wsState = "auth_error";
          wsError = "Serveur local non authentifié (auth_ok reçu sans preuve HMAC).";
          detachAndCloseSocket(socket);
          ws = null;
          return;
        }
        wsAuthenticated = true;
        wsState = "connected";
        wsError = "";
        if (typeof msg.reconnect_token === "string") {
          lastReconnectToken = msg.reconnect_token;
        }
        reconnectDelay = 1500;
        stopHeartbeat();
        heartbeatTimer = setInterval(() => {
          if (ws === socket && socket.readyState === WebSocket.OPEN) {
            try {
              socket.send(JSON.stringify({ type: "ping" }));
            } catch {}
          }
        }, 20000);
        return;
      }

      if (msg.type === "auth_error") {
        wsAuthenticated = false;
        wsState = "auth_error";
        wsError = msg.error || "Jeton refusé par WebAspi.";
        return;
      }

      if (msg.type === "rpc_request") {
        if (!serverVerified || !wsAuthenticated || wsState !== "connected") {
          return;
        }
        handleRpcRequest(msg);
      }
    };

    socket.onerror = () => {
      if (ws !== socket) return;
      wsAuthenticated = false;
      if (wsState !== "auth_error") {
        wsState = "disconnected";
        wsError = "WebAspi injoignable.";
      }
    };

    socket.onclose = (ev) => {
      if (ws !== socket) return;
      stopHeartbeat();
      wsAuthenticated = false;
      ws = null;
      if (ev && (ev.code === 4003 || ev.code === 4009)) {
        lastReconnectToken = "";
        wsState = "auth_error";
        wsError = ev.code === 4009 ? "Profil déjà connecté." : "Jeton refusé ou révoqué par WebAspi.";
        return;
      }
      if (wsState !== "auth_error") {
        wsState = "disconnected";
        scheduleReconnect(false);
      }
    };
  } finally {
    isConnecting = false;
  }
}

async function ensureContentScript(tabId) {
  try {
    const ping = await api.tabs.sendMessage(tabId, { type: "WEBASPI_PING" });
    if (ping && ping.ok) return true;
  } catch {
    // Not injected yet (e.g. tab existed before extension reload)
  }
  try {
    await api.scripting.executeScript({
      target: { tabId },
      files: ["browser-polyfill.js", "content.js"],
    });
    await sleep(60);
    return true;
  } catch {
    return false;
  }
}

async function getCookiesForUrl(rawUrl) {
  if (!rawUrl || !/^https?:\/\//i.test(rawUrl)) return [];
  const seen = new Set();
  const collected = [];
  const push = (list) => {
    for (const c of list || []) {
      const k = `${c.domain}|${c.path}|${c.name}`;
      if (!seen.has(k)) {
        seen.add(k);
        collected.push({
          name: c.name,
          value: c.value,
          domain: c.domain,
          path: c.path,
          secure: Boolean(c.secure),
          expirationDate: c.expirationDate,
        });
      }
    }
  };
  try {
    // Only collect cookies strictly applicable to rawUrl (no public-suffix widening)
    push(await api.cookies.getAll({ url: rawUrl }));
    const host = new URL(rawUrl).hostname.toLowerCase();
    // Companion domains matched strictly by exact host or dot-boundary suffix (never .includes())
    if (hostMatchesDomain(host, "fb.watch") || hostMatchesDomain(host, "facebook.com")) {
      push(await api.cookies.getAll({ domain: "facebook.com" }));
    } else if (hostMatchesDomain(host, "instagr.am") || hostMatchesDomain(host, "instagram.com")) {
      push(await api.cookies.getAll({ domain: "instagram.com" }));
    } else if (
      hostMatchesDomain(host, "youtu.be") ||
      hostMatchesDomain(host, "youtube.com") ||
      hostMatchesDomain(host, "youtube-nocookie.com")
    ) {
      push(await api.cookies.getAll({ domain: "youtube.com" }));
    } else if (hostMatchesDomain(host, "dai.ly") || hostMatchesDomain(host, "dailymotion.com")) {
      push(await api.cookies.getAll({ domain: "dailymotion.com" }));
    } else if (hostMatchesDomain(host, "redd.it") || hostMatchesDomain(host, "v.redd.it") || hostMatchesDomain(host, "reddit.com")) {
      push(await api.cookies.getAll({ domain: "reddit.com" }));
    } else if (hostMatchesDomain(host, "x.com") || hostMatchesDomain(host, "twitter.com") || hostMatchesDomain(host, "t.co")) {
      push(await api.cookies.getAll({ domain: "x.com" }));
      push(await api.cookies.getAll({ domain: "twitter.com" }));
    } else if (hostMatchesDomain(host, "tiktok.com")) {
      push(await api.cookies.getAll({ domain: "tiktok.com" }));
    }
  } catch {
    // ignore restricted pages
  }
  return collected;
}

async function rpcListTabs() {
  const tabs = await api.tabs.query({});
  const result = [];
  for (const t of tabs) {
    if (!t.url || !/^https?:\/\//i.test(t.url)) continue;
    let domain = "";
    try {
      domain = new URL(t.url).hostname.replace(/^www\./, "");
    } catch {
      domain = "";
    }
    const streamMap = tabStreams.get(t.id);
    result.push({
      id: t.id,
      windowId: t.windowId,
      title: t.title || domain || "Onglet",
      url: t.url,
      domain,
      favIconUrl: t.favIconUrl || "",
      active: Boolean(t.active),
      stream_count: streamMap ? streamMap.size : 0,
    });
  }
  return { tabs: result };
}

function arrayBufferToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  const chunkSize = 0x8000;
  let binary = "";
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

async function fetchPreviewAsDataUrl(rawUrl, timeoutMs = 1200) {
  if (!rawUrl || !/^https?:\/\//i.test(rawUrl)) return "";
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(rawUrl, { signal: controller.signal, credentials: "omit" });
    if (!res || !res.ok) return "";
    const ct = (res.headers.get("content-type") || "").toLowerCase();
    if (!ct.startsWith("image/")) return "";
    const buf = await res.arrayBuffer();
    if (!buf || buf.byteLength === 0 || buf.byteLength > 350000) return "";
    return `data:${ct.split(";")[0]};base64,${arrayBufferToBase64(buf)}`;
  } catch {
    return "";
  } finally {
    clearTimeout(timer);
  }
}

async function rpcCaptureTab(payload) {
  let tab = null;
  if (payload && typeof payload.tabId === "number") {
    try {
      tab = await api.tabs.get(payload.tabId);
    } catch {
      tab = null;
    }
  }
  if (!tab) {
    const activeTabs = await api.tabs.query({ active: true, lastFocusedWindow: true });
    tab = activeTabs.find((t) => t.url && /^https?:\/\//i.test(t.url)) || null;
  }
  if (!tab) {
    const allTabs = await api.tabs.query({});
    tab = allTabs.find((t) => t.url && /^https?:\/\//i.test(t.url)) || null;
  }
  if (!tab || !tab.url || !/^https?:\/\//i.test(tab.url)) {
    throw new Error("Aucun onglet web capturable trouvé dans le navigateur.");
  }

  // Restore minimized window so Chromium can repaint the tab before capture
  try {
    const win = await api.windows.get(tab.windowId);
    if (win && win.state === "minimized") {
      await api.windows.update(tab.windowId, { state: "normal" });
      await sleep(180);
    }
  } catch {
    // ignore
  }

  // Chromium captureVisibleTab captures the active tab of the target window.
  if (!tab.active) {
    await api.tabs.update(tab.id, { active: true });
    await sleep(140);
  }

  // 1. Prepare DOM & wait for eager image decode + 2 rAF BEFORE screenshot
  let zones = [];
  let viewportW = 1280;
  let viewportH = 720;
  const injected = await ensureContentScript(tab.id);
  if (injected) {
    try {
      const scan = await api.tabs.sendMessage(tab.id, { type: "WEBASPI_PREPARE_AND_SCAN" });
      if (scan) {
        zones = Array.isArray(scan.zones) ? scan.zones : [];
        viewportW = scan.viewportW || viewportW;
        viewportH = scan.viewportH || viewportH;
      }
    } catch {
      try {
        const fallback = await api.tabs.sendMessage(tab.id, { type: "WEBASPI_SCAN_VIEWPORT" });
        if (fallback) {
          zones = Array.isArray(fallback.zones) ? fallback.zones : [];
          viewportW = fallback.viewportW || viewportW;
          viewportH = fallback.viewportH || viewportH;
        }
      } catch {
        zones = [];
      }
    }
  }

  // 2. Capture screenshot once compositor has painted
  const screenshotDataUrl = await api.tabs.captureVisibleTab(tab.windowId, {
    format: "jpeg",
    quality: 82,
  });

  // 3. Prefetch fallback previews in RAM (bypasses CORP/Referer restrictions in WebView)
  const needsPrefetch = zones.filter((z) => {
    if (!z || z.preview_data_url || !z.preview_url) return false;
    if (z.kind === "player" || z.kind === "iframe") return true;
    if (!z.img_ready) return true;
    return /(cdninstagram|fbcdn|xhcdn|phncdn|xvideos-cdn)/i.test(z.preview_url);
  });
  await Promise.allSettled(
    needsPrefetch.slice(0, 16).map(async (z) => {
      const dataUrl = await fetchPreviewAsDataUrl(z.preview_url, 1200);
      if (dataUrl) z.preview_data_url = dataUrl;
    })
  );

  const streamMap = tabStreams.get(tab.id);
  const streams = streamMap
    ? Array.from(streamMap.values()).sort((a, b) => b.detected_at - a.detected_at)
    : [];
  const cookies = await getCookiesForUrl(tab.url);

  return {
    tab_id: tab.id,
    window_id: tab.windowId,
    url: tab.url,
    title: tab.title || tab.url,
    screenshot_data_url: screenshotDataUrl,
    viewport_w: viewportW,
    viewport_h: viewportH,
    zones,
    streams,
    cookies,
  };
}

async function rpcInspectPoint(payload) {
  const tabId = payload && payload.tabId;
  const normX = payload && payload.normX;
  const normY = payload && payload.normY;
  if (typeof tabId !== "number" || typeof normX !== "number" || typeof normY !== "number") {
    throw new Error("Paramètres inspect_point invalides.");
  }
  const injected = await ensureContentScript(tabId);
  if (!injected) {
    const tab = await api.tabs.get(tabId);
    return { kind: "point", url: tab.url, page_url: tab.url, title: tab.title || "" };
  }
  const resp = await api.tabs.sendMessage(tabId, {
    type: "WEBASPI_INSPECT_POINT",
    normX,
    normY,
  });
  return resp || { kind: "point", url: "", page_url: "", title: "" };
}

async function rpcScrollTab(payload) {
  const tabId = payload && payload.tabId;
  const direction = (payload && payload.direction) || "down";
  if (typeof tabId !== "number") {
    throw new Error("Paramètre tabId manquant pour scroll_tab.");
  }
  const injected = await ensureContentScript(tabId);
  if (!injected) {
    return { ok: false, scrollY: 0 };
  }
  try {
    const resp = await api.tabs.sendMessage(tabId, {
      type: "WEBASPI_SCROLL_VIEWPORT",
      direction,
    });
    return resp || { ok: true, scrollY: 0 };
  } catch {
    return { ok: false, scrollY: 0 };
  }
}

async function handleRpcRequest(msg) {
  const reqId = msg.req_id;
  const action = msg.action;
  const payload = msg.payload || {};
  try {
    let data = {};
    if (action === "list_tabs") {
      data = await rpcListTabs();
    } else if (action === "capture_tab") {
      data = await rpcCaptureTab(payload);
    } else if (action === "inspect_point") {
      data = await rpcInspectPoint(payload);
    } else if (action === "scroll_tab") {
      data = await rpcScrollTab(payload);
    } else {
      throw new Error(`Action RPC inconnue : ${action}`);
    }
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "rpc_response", req_id: reqId, ok: true, data }));
    }
  } catch (err) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(
        JSON.stringify({
          type: "rpc_response",
          req_id: reqId,
          ok: false,
          error: String((err && err.message) || err),
        })
      );
    }
  }
}

api.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || !msg.type) return;

  if (msg.type === "POPUP_GET_STATUS") {
    const tabId = msg.tabId;
    const streamMap = typeof tabId === "number" ? tabStreams.get(tabId) : null;
    Promise.all([getStoredToken(), getOrCreateClientIdentity()]).then(([token, identity]) => {
      sendResponse({
        wsState,
        wsError,
        hasToken: Boolean(token),
        clientId: identity.clientId,
        profileName: identity.profileName,
        streams: streamMap ? Array.from(streamMap.values()).sort((a, b) => b.detected_at - a.detected_at) : [],
      });
    });
    return true;
  }

  if (msg.type === "POPUP_SET_PROFILE_NAME") {
    const profileName = String(msg.profileName || "").trim().slice(0, 60);
    api.storage.local.set({ webaspi_profile_name: profileName }).then(() => {
      if (ws && ws.readyState === WebSocket.OPEN && wsState === "connected") {
        try {
          ws.send(
            JSON.stringify({
              type: "update_info",
              info: {
                profile_name: profileName,
                browser: navigator.userAgent.includes("Edg/") ? "Edge" : "Chrome",
                version: api.runtime.getManifest().version,
              },
            })
          );
        } catch {}
      }
      sendResponse({ ok: true, profileName });
    });
    return true;
  }

  if (msg.type === "POPUP_SET_TOKEN") {
    const token = String(msg.token || "").trim();
    api.storage.local.set({ webaspi_token: token }).then(async () => {
      wsState = "connecting";
      await connectWebSocket(true);
      await sleep(300);
      sendResponse({ ok: true, wsState, wsError });
    });
    return true;
  }

  if (msg.type === "POPUP_RECONNECT") {
    connectWebSocket(true).then(() => {
      sendResponse({ ok: true, wsState, wsError });
    });
    return true;
  }

  if (msg.type === "POPUP_CAPTURE_NOW") {
    const tabId = msg.tabId;
    getOrCreateClientIdentity().then((identity) => {
      if (ws && ws.readyState === WebSocket.OPEN && wsState === "connected") {
        try {
          ws.send(
            JSON.stringify({
              type: "tabs_changed",
              payload: {
                requestCaptureClientId: identity.clientId,
                requestCaptureTabId: tabId,
              },
            })
          );
        } catch {}
        sendResponse({ ok: true });
      } else {
        sendResponse({ ok: false, error: "WebAspi non connecté." });
      }
    });
    return true;
  }
});

api.alarms.create("webaspi_keepalive", { periodInMinutes: 0.5 });
api.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "webaspi_keepalive") {
    registerContextMenus();
connectWebSocket(false);
  }
});

registerContextMenus();
connectWebSocket(false);
