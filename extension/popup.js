const api = globalThis.webaspiBrowser || globalThis.chrome;
let activeTab = null;

function $(id) {
  return document.getElementById(id);
}

function escapeHtml(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function fmtSize(bytes) {
  if (!bytes || bytes <= 0) return "";
  const mb = bytes / (1024 * 1024);
  return mb >= 1 ? `${mb.toFixed(1)} Mo` : `${Math.round(bytes / 1024)} Ko`;
}

async function refresh() {
  const resp = await api.runtime.sendMessage({
    type: "POPUP_GET_STATUS",
    tabId: activeTab ? activeTab.id : undefined,
  });
  const el = $("conn-status");
  if (resp.wsState === "connected") {
    el.textContent = "Connecté à WebAspi";
    el.className = "sub ok";
    $("pair-box").style.opacity = "0.75";
  } else if (resp.wsState === "auth_error") {
    el.textContent = resp.wsError || "Jeton requis";
    el.className = "sub warn";
    $("pair-box").style.opacity = "1";
  } else if (resp.wsState === "connecting") {
    el.textContent = "Connexion…";
    el.className = "sub";
  } else {
    el.textContent = "WebAspi fermé ou hors ligne";
    el.className = "sub err";
  }

  const nameInput = $("profile-name-input");
  if (nameInput && !nameInput.matches(":focus")) {
    nameInput.value = resp.profileName || "";
  }

  const streams = resp.streams || [];
  const box = $("stream-list");
  if (!streams.length) {
    box.innerHTML = `<div class="empty">Aucun flux direct intercepté sur cet onglet.</div>`;
    return;
  }
  box.innerHTML = streams
    .map(
      (s) => `
      <div class="stream-item">
        <div class="stream-meta">
          <span class="badge ${s.drm_suspected ? "drm" : ""}">${s.drm_suspected ? "DRM" : escapeHtml((s.stream_type || "video").toUpperCase())}</span>
          <span class="size">${escapeHtml(fmtSize(s.size_bytes))}</span>
        </div>
        <div class="url" title="${escapeHtml(s.url)}">${escapeHtml(s.url)}</div>
      </div>
    `
    )
    .join("");
}

document.addEventListener("DOMContentLoaded", async () => {
  const [tab] = await api.tabs.query({ active: true, currentWindow: true });
  activeTab = tab || null;

  await refresh();

  $("btn-pair").addEventListener("click", async () => {
    const token = $("token-input").value.trim();
    if (!token) {
      $("foot-msg").textContent = "Colle d'abord le jeton copié depuis WebAspi.";
      return;
    }
    const res = await api.runtime.sendMessage({ type: "POPUP_SET_TOKEN", token });
    $("token-input").value = "";
    $("foot-msg").textContent =
      res && res.wsState === "connected" ? "Appairage réussi !" : "Jeton enregistré — reconnexion en cours…";
    await refresh();
  });

  $("btn-reconnect").addEventListener("click", async () => {
    await api.runtime.sendMessage({ type: "POPUP_RECONNECT" });
    setTimeout(refresh, 350);
  });

  $("btn-save-profile").addEventListener("click", async () => {
    const profileName = $("profile-name-input").value.trim();
    await api.runtime.sendMessage({ type: "POPUP_SET_PROFILE_NAME", profileName });
    $("foot-msg").textContent = profileName
      ? `Profil renommé : ${profileName}`
      : "Nom de profil effacé (numérotation auto).";
    await refresh();
  });

  $("btn-capture-now").addEventListener("click", async () => {
    const res = await api.runtime.sendMessage({
      type: "POPUP_CAPTURE_NOW",
      tabId: activeTab ? activeTab.id : undefined,
    });
    $("foot-msg").textContent =
      res && res.ok ? "Demande envoyée à WebAspi !" : (res && res.error) || "Erreur.";
  });
});
