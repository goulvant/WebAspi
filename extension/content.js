(() => {
  if (globalThis.__webaspiContentLoaded) return;
  globalThis.__webaspiContentLoaded = true;

  const api = globalThis.webaspiBrowser || globalThis.chrome;

  const VIDEO_LINK_RE =
    /(\/watch\?.*v=|\/shorts\/|\/playlist\?.*list=|\/videos\/|\/moments\/|\/video\/|\/embed\/|\.(mp4|webm|m3u8|mpd)(\?|$))/i;

  function toAbsUrl(href) {
    if (!href || href.startsWith("javascript:") || href.startsWith("blob:") || href.startsWith("data:")) {
      return "";
    }
    try {
      const u = new URL(href, location.href);
      return u.protocol === "http:" || u.protocol === "https:" ? u.href : "";
    } catch {
      return "";
    }
  }

  function isPlaylistUrl(url) {
    return /\/playlist\?.*list=/i.test(url);
  }

  function isVisibleRect(rect, minW = 90, minH = 54) {
    const vw = window.innerWidth || 1;
    const vh = window.innerHeight || 1;
    if (rect.width < minW || rect.height < minH) return false;
    if (rect.bottom <= 4 || rect.top >= vh - 4 || rect.right <= 4 || rect.left >= vw - 4) return false;
    return true;
  }

  function normRect(rect) {
    const vw = window.innerWidth || 1;
    const vh = window.innerHeight || 1;
    const left = Math.max(0, Math.min(vw, rect.left));
    const top = Math.max(0, Math.min(vh, rect.top));
    const right = Math.max(left, Math.min(vw, rect.right));
    const bottom = Math.max(top, Math.min(vh, rect.bottom));
    return {
      nx: Number((left / vw).toFixed(4)),
      ny: Number((top / vh).toFixed(4)),
      nw: Number(((right - left) / vw).toFixed(4)),
      nh: Number(((bottom - top) / vh).toFixed(4)),
    };
  }

  function cleanText(text) {
    return String(text || "").replace(/\s+/g, " ").trim().slice(0, 140);
  }

  function extractYouTubeId(url) {
    if (!url) return "";
    try {
      const u = new URL(url);
      if (u.hostname.includes("youtu.be")) {
        const id = u.pathname.replace(/^\/+/, "").split("/")[0];
        return /^[a-zA-Z0-9_-]{11}$/.test(id) ? id : "";
      }
      if (u.hostname.includes("youtube.com") || u.hostname.includes("youtube-nocookie.com")) {
        if (u.searchParams.has("v")) {
          const v = u.searchParams.get("v") || "";
          return /^[a-zA-Z0-9_-]{11}$/.test(v) ? v : "";
        }
        const m = u.pathname.match(/^\/(?:shorts|embed|live)\/([a-zA-Z0-9_-]{11})/);
        if (m) return m[1];
      }
    } catch {
      return "";
    }
    return "";
  }

  function getPageOgImage() {
    const selectors = [
      'meta[property="og:image"]',
      'meta[property="og:image:secure_url"]',
      'meta[name="twitter:image"]',
      'meta[itemprop="thumbnailUrl"]',
    ];
    for (const sel of selectors) {
      const meta = document.querySelector(sel);
      if (!meta) continue;
      const content = toAbsUrl(meta.getAttribute("content") || "");
      if (content) return content;
    }
    return "";
  }

  function extractImgUrl(img) {
    if (!img) return "";
    const candidates = [
      img.currentSrc,
      img.getAttribute("src"),
      img.getAttribute("data-src"),
      img.getAttribute("data-lazy-src"),
      img.getAttribute("data-original"),
      img.getAttribute("data-thumb_url"),
      img.getAttribute("data-mediumthumb"),
    ];
    for (const raw of candidates) {
      const abs = toAbsUrl(raw || "");
      if (abs) return abs;
    }
    const srcset = img.getAttribute("srcset") || "";
    if (srcset) {
      const first = srcset.split(",")[0].trim().split(/\s+/)[0];
      const abs = toAbsUrl(first);
      if (abs) return abs;
    }
    return "";
  }

  function extractBgImageUrl(el) {
    if (!el || !window.getComputedStyle) return "";
    try {
      const bg = window.getComputedStyle(el).backgroundImage || "";
      const m = bg.match(/url\(["']?([^"')]+)["']?\)/i);
      if (m) return toAbsUrl(m[1]);
    } catch {
      return "";
    }
    return "";
  }

  function captureVideoFrameDataUrl(video) {
    if (!video || video.readyState < 2 || !video.videoWidth || !video.videoHeight) return "";
    try {
      const maxW = 420;
      const scale = Math.min(1, maxW / video.videoWidth);
      const cw = Math.max(16, Math.round(video.videoWidth * scale));
      const ch = Math.max(9, Math.round(video.videoHeight * scale));
      const canvas = document.createElement("canvas");
      canvas.width = cw;
      canvas.height = ch;
      const ctx = canvas.getContext("2d");
      if (!ctx) return "";
      ctx.drawImage(video, 0, 0, cw, ch);
      return canvas.toDataURL("image/jpeg", 0.72);
    } catch {
      // Cross-origin tainted canvas
      return "";
    }
  }

  function extractZonePreview(el, kind, targetUrl, cardEl) {
    let previewDataUrl = "";
    let previewUrl = "";
    let imgReady = false;

    const ytId = extractYouTubeId(targetUrl) || extractYouTubeId(location.href);

    if (kind === "player" && el && el.tagName === "VIDEO") {
      previewDataUrl = captureVideoFrameDataUrl(el);
      const poster = toAbsUrl(el.getAttribute("poster") || "");
      if (poster) {
        previewUrl = poster;
      } else if (ytId) {
        previewUrl = `https://i.ytimg.com/vi/${ytId}/hqdefault.jpg`;
      } else if (cardEl) {
        const siblingImg = cardEl.querySelector("img");
        previewUrl = extractImgUrl(siblingImg);
      }
      if (!previewUrl) previewUrl = getPageOgImage();
      return { preview_data_url: previewDataUrl, preview_url: previewUrl, img_ready: Boolean(previewDataUrl) };
    }

    if (kind === "iframe") {
      if (ytId) {
        previewUrl = `https://i.ytimg.com/vi/${ytId}/hqdefault.jpg`;
      } else {
        previewUrl = getPageOgImage();
      }
      return { preview_data_url: "", preview_url: previewUrl, img_ready: false };
    }

    // Thumbnail / playlist
    const imgEl = el && el.tagName === "IMG" ? el : (el && el.querySelector ? el.querySelector("img") : null);
    if (imgEl) {
      previewUrl = extractImgUrl(imgEl);
      imgReady = Boolean(imgEl.complete && imgEl.naturalWidth > 0);
    }
    if (!previewUrl && el) {
      previewUrl = extractBgImageUrl(el) || (cardEl ? extractBgImageUrl(cardEl) : "");
    }
    if (!previewUrl && ytId) {
      previewUrl = `https://i.ytimg.com/vi/${ytId}/mqdefault.jpg`;
    }
    return { preview_data_url: "", preview_url: previewUrl, img_ready: imgReady };
  }

  function sleepMs(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  async function prepareAndScanViewport() {
    const imgs = document.querySelectorAll("img");
    const decodePromises = [];
    for (const img of imgs) {
      const rect = img.getBoundingClientRect();
      if (!isVisibleRect(rect, 60, 40)) continue;
      if (img.loading === "lazy") {
        img.loading = "eager";
      }
      if (!img.getAttribute("src") && !img.currentSrc) {
        const lazySrc = img.getAttribute("data-src") || img.getAttribute("data-lazy-src") || img.getAttribute("data-original");
        const abs = toAbsUrl(lazySrc || "");
        if (abs) img.src = abs;
      }
      if ((!img.complete || img.naturalWidth === 0) && decodePromises.length < 25) {
        if (typeof img.decode === "function") {
          decodePromises.push(img.decode().catch(() => {}));
        }
      }
    }
    if (decodePromises.length > 0) {
      await Promise.race([Promise.allSettled(decodePromises), sleepMs(260)]);
    }
    await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    return scanViewportZones();
  }

  function extractTitleFromContainer(el) {
    if (!el) return "";
    const selectors = [
      "#video-title",
      "#video-title-link",
      ".video-thumb__title",
      ".thumb-under .title",
      "[title]",
      "h3",
      "h2",
      "img[alt]",
    ];
    for (const sel of selectors) {
      const node = el.querySelector(sel);
      if (!node) continue;
      const t =
        cleanText(node.getAttribute("title")) ||
        cleanText(node.getAttribute("aria-label")) ||
        cleanText(node.getAttribute("alt")) ||
        cleanText(node.textContent);
      if (t && t.length >= 2) return t;
    }
    return cleanText(el.getAttribute("title") || el.getAttribute("aria-label") || "");
  }

  function isInstagramHost(host) {
    return /(^|\.)(instagram\.com|instagr\.am)$/i.test(String(host || ""));
  }

  function isFacebookHost(host) {
    return /(^|\.)(facebook\.com|fb\.watch)$/i.test(String(host || ""));
  }

  function isTikTokHost(host) {
    return /(^|\.)tiktok\.com$/i.test(String(host || ""));
  }

  function isTwitterHost(host) {
    return /(^|\.)(x\.com|twitter\.com)$/i.test(String(host || ""));
  }

  function isRedditHost(host) {
    return /(^|\.)reddit\.com$/i.test(String(host || ""));
  }

  function isSocialHost(host) {
    return isInstagramHost(host) || isFacebookHost(host);
  }

  function isFeedHost(host) {
    return isSocialHost(host) || isTikTokHost(host) || isTwitterHost(host) || isRedditHost(host);
  }

  function normalizeSocialHref(url) {
    if (!url) return "";
    try {
      const u = new URL(url);
      if (isFacebookHost(u.hostname)) {
        // yt-dlp FacebookReelIE matches /reel/<id> (singular)
        const reelsMatch = u.pathname.match(/^\/reels\/(\d+)\/?$/i);
        if (reelsMatch) {
          u.pathname = `/reel/${reelsMatch[1]}`;
        }
      }
      if (isSocialHost(u.hostname)) {
        const dropPrefixes = ["__cft__", "utm_"];
        const dropKeys = new Set(["__tn__", "fbclid", "igsh", "igshid", "notif_id", "notif_t", "ref"]);
        for (const k of Array.from(u.searchParams.keys())) {
          if (dropKeys.has(k) || dropPrefixes.some((p) => k.startsWith(p))) {
            u.searchParams.delete(k);
          }
        }
      }
      return u.href;
    } catch {
      return url;
    }
  }

  function isDirectSocialPostUrl(url) {
    if (!url) return false;
    try {
      const u = new URL(url);
      const p = u.pathname;
      if (isInstagramHost(u.hostname)) {
        if (/\/(reels\/audio|explore\/tags|accounts|direct|liked_by)\b/i.test(p)) return false;
        return /^\/(?:[^/]+\/)?(?:reel|reels|tv|p)\/[^/?#]+/i.test(p) || /^\/stories\/[^/?#]+/i.test(p);
      }
      if (isFacebookHost(u.hostname)) {
        if (u.hostname.endsWith("fb.watch")) return p.length > 1;
        if (/^\/(?:reel|reels)\/\d+/i.test(p)) return true;
        if (/^\/watch(?:\/live)?\/?$/i.test(p) && (u.searchParams.has("v") || u.searchParams.has("video_id"))) return true;
        if (/^\/[^/]+\/videos\/[^/]+/i.test(p) || /^\/videos\/\d+/i.test(p)) return true;
        if (/^\/(?:video\.php|story\.php|permalink\.php)$/i.test(p) && (u.searchParams.has("v") || u.searchParams.has("story_fbid"))) return true;
        if (/^\/share\/[rv]\/[^/?#]+/i.test(p)) return true;
        if (/^\/groups\/[^/]+\/(?:permalink|posts)\/[^/?#]+/i.test(p)) return true;
      }
    } catch {
      return false;
    }
    return false;
  }

  const NON_VIDEO_PATH_RE =
    /^\/(?:login|signin|signup|register|account|settings|cart|checkout|privacy|terms|about|contact|help|search|tags?|categor(?:y|ies)|models|pornstars|channels|users?|profiles?)(?:\/|$)/i;
  const DURATION_TEXT_RE = /^\s*(?:\d{1,2}:)?\d{1,2}:\d{2}\s*$/;

  function isKnownPlatformVideoHref(url) {
    if (!url) return false;
    try {
      const u = new URL(url);
      const h = u.hostname.toLowerCase();
      const p = u.pathname;
      if (h.includes("dailymotion.") && /\/video\/[a-z0-9]+/i.test(p)) return true;
      if (h === "dai.ly" && /^\/[a-z0-9]+/i.test(p)) return true;
      if (h.includes("vimeo.com") && (/^\/\d+/.test(p) || /\/channels\/[^/]+\/\d+/.test(p) || /\/video\/\d+/.test(p))) return true;
      if (isTikTokHost(h) && /\/@[^/]+\/video\/\d+/i.test(p)) return true;
      if (isTikTokHost(h) && /\/video\/\d+/i.test(p)) return true;
      if (h.includes("twitch.tv") && (/\/videos\/\d+/i.test(p) || /\/clip\/[^/?#]+/i.test(p))) return true;
      if (h === "clips.twitch.tv" && p.length > 1) return true;
      if (isTwitterHost(h) && /\/status(?:es)?\/\d+/i.test(p)) return true;
      if (isRedditHost(h) && /\/comments\/[a-z0-9]+/i.test(p)) return true;
      if (h.includes("rumble.com") && /^\/v(?!ideos)[a-z0-9._-]+/i.test(p)) return true;
      if (h.includes("arte.tv") && /\/[a-z]{2}\/videos\/[^/?#]+/i.test(p)) return true;
      if (h.includes("france.tv") && /\.html$/i.test(p)) return true;
      if (h.includes("bilibili.com") && /\/video\/BV[a-zA-Z0-9]+/i.test(p)) return true;
      if (h.includes("odysee.com") && /^\/@[^/]+\/[^/?#]+/i.test(p)) return true;
      if (h.includes("pornhub.") && /\/view_video\.php/i.test(p) && u.searchParams.has("viewkey")) return true;
      if (h.includes("xvideos.") && /\/video[.\d][a-z0-9._-]*/i.test(p)) return true;
      if (h.includes("xnxx.") && /\/video-[a-z0-9]+/i.test(p)) return true;
      if (h.includes("youporn.") && /\/watch\/\d+/i.test(p)) return true;
      if (h.includes("redtube.") && /^\/\d+/i.test(p)) return true;
      if (h.includes("spankbang.") && /\/[a-z0-9]+\/(?:video|play)\b/i.test(p)) return true;
      if (h.includes("eporner.") && /\/(?:hd-porn|video-)[a-z0-9]+/i.test(p)) return true;
    } catch {
      return false;
    }
    return false;
  }

  function isHeuristicVideoCard(anchor, rawUrl, mediaRect) {
    if (!anchor || !rawUrl || !mediaRect) return false;
    if (mediaRect.width < 100 || mediaRect.height < 56) return false;
    try {
      const u = new URL(rawUrl);
      if (NON_VIDEO_PATH_RE.test(u.pathname)) return false;
      if (u.pathname === "/" && !u.search) return false;
    } catch {
      return false;
    }

    const hasMedia = Boolean(anchor.querySelector("img, video, picture"));
    if (!hasMedia) return false;

    // 1. Inline/hover video preview or video data attributes
    if (
      anchor.querySelector("video, [data-preview], [data-video-preview], [data-mediabook], [data-webm], [data-mp4]") ||
      anchor.hasAttribute("data-preview") ||
      anchor.hasAttribute("data-mediabook")
    ) {
      return true;
    }

    // 2. Explicit video/play class names or aria labels
    const cls = `${anchor.className || ""} ${anchor.getAttribute("aria-label") || ""}`.toLowerCase();
    if (/(video-thumb|thumb-video|play-icon|btn-play|video-duration|vcard|videocard)/i.test(cls)) {
      return true;
    }

    // 3. Duration badge inside anchor or compact parent card
    const scope =
      anchor.closest("article, [role='article'], .video-item, .thumb, .video-card, li") || anchor;
    const badgeNodes = scope.querySelectorAll("span, div, time");
    let checked = 0;
    for (const node of badgeNodes) {
      if (checked++ > 25) break;
      if (node.children.length > 0) continue;
      const txt = (node.textContent || "").trim();
      if (!txt || txt.length > 12) continue;
      if (DURATION_TEXT_RE.test(txt) || /^(live|en direct)$/i.test(txt)) {
        return true;
      }
      const ncls = String(node.className || "").toLowerCase();
      if (/(duration|video-duration|play-icon|btn-play)/i.test(ncls)) {
        return true;
      }
    }
    return false;
  }

  function isLikelyVideoHref(url) {
    if (!url) return false;
    if (isDirectSocialPostUrl(url)) return true;
    if (isKnownPlatformVideoHref(url)) return true;
    if (VIDEO_LINK_RE.test(url)) return true;
    try {
      const u = new URL(url);
      if (u.hostname.includes("xhamster") && /\/videos\//i.test(u.pathname)) return true;
      if (u.hostname.includes("youtube") && (/^\/watch$/i.test(u.pathname) || /^\/shorts\//i.test(u.pathname))) {
        return true;
      }
    } catch {
      return false;
    }
    return false;
  }

  function extractSocialTitle(container) {
    if (!container) return cleanText(document.title);
    const selectors = ["img[alt]", "h2", "h3", "[dir='auto']"];
    for (const sel of selectors) {
      const nodes = container.querySelectorAll(sel);
      for (const node of nodes) {
        const t = cleanText(node.getAttribute("alt") || node.textContent);
        if (t && t.length >= 4 && !/^(j'aime|like|commenter|comment|partager|share|suivre|follow)$/i.test(t)) {
          return t;
        }
      }
    }
    return cleanText(document.title);
  }

  function resolveSocialPostFromElement(el) {
    if (!isSocialHost(location.hostname)) return null;

    if (isDirectSocialPostUrl(location.href)) {
      const normalized = normalizeSocialHref(location.href);
      const card = el && el.closest ? el.closest("article, [role='article']") : null;
      return {
        kind: /\/stories\//i.test(normalized) ? "story" : "player",
        url: normalized,
        page_url: location.href,
        title: extractSocialTitle(card),
      };
    }

    // Feed / profile / Watch: locate enclosing single-post container
    let container = el && el.closest ? el.closest("article, [role='article']") : null;
    if (!container && el) {
      let cur = el.parentElement;
      for (let i = 0; i < 14 && cur && cur !== document.body; i++) {
        const role = cur.getAttribute && cur.getAttribute("role");
        if (role === "feed" || role === "main" || cur.tagName === "MAIN") break;
        const found = cur.querySelectorAll("a[href]");
        let matchCount = 0;
        for (const a of found) {
          const abs = toAbsUrl(a.getAttribute("href"));
          if (isDirectSocialPostUrl(abs)) {
            matchCount++;
            break;
          }
        }
        if (matchCount > 0) {
          container = cur;
          break;
        }
        cur = cur.parentElement;
      }
    }

    if (container) {
      const links = container.querySelectorAll("a[href]");
      let bestUrl = "";
      let bestScore = -1;
      for (const a of links) {
        const raw = toAbsUrl(a.getAttribute("href"));
        if (!isDirectSocialPostUrl(raw)) continue;
        const norm = normalizeSocialHref(raw);
        let score = 1;
        if (/\/reel\//i.test(norm)) score = 5;
        else if (/\/p\//i.test(norm) || /\/tv\//i.test(norm)) score = 4;
        else if (/\/watch\//i.test(norm) || /\/videos\//i.test(norm)) score = 4;
        else if (/\/share\/[rv]\//i.test(norm)) score = 3;
        if (score > bestScore) {
          bestScore = score;
          bestUrl = norm;
        }
      }
      if (bestUrl) {
        return {
          kind: "player",
          url: bestUrl,
          page_url: location.href,
          title: extractSocialTitle(container),
        };
      }
    }

    return {
      kind: "player",
      url: normalizeSocialHref(location.href),
      page_url: location.href,
      title: cleanText(document.title),
    };
  }

  function resolveFeedPostFromElement(el) {
    const host = location.hostname.toLowerCase();
    if (isSocialHost(host)) {
      return resolveSocialPostFromElement(el);
    }

    // TikTok infinite feed
    if (isTikTokHost(host)) {
      if (/\/video\/\d+/i.test(location.href)) {
        return { kind: "player", url: normalizeSocialHref(location.href), page_url: location.href, title: cleanText(document.title) };
      }
      const item = el && el.closest ? el.closest("[data-e2e*='item-container'], [class*='DivItemContainer'], article") : null;
      if (item) {
        const vLink = item.querySelector("a[href*='/video/']");
        if (vLink) {
          const abs = toAbsUrl(vLink.getAttribute("href"));
          if (abs) return { kind: "player", url: abs, page_url: location.href, title: extractSocialTitle(item) };
        }
        const wrapper = item.querySelector("[id^='xgwrapper-']");
        const author = item.querySelector("a[href^='/@']");
        if (wrapper) {
          const m = wrapper.id.match(/xgwrapper-\d+-(\d{15,22})/);
          if (m) {
            const handle = author ? (author.getAttribute("href") || "").split("?")[0].replace(/\/$/, "") : "/@tiktok";
            return {
              kind: "player",
              url: `https://www.tiktok.com${handle}/video/${m[1]}`,
              page_url: location.href,
              title: extractSocialTitle(item),
            };
          }
        }
      }
      return null;
    }

    // X / Twitter feed
    if (isTwitterHost(host)) {
      if (/\/status\/\d+/i.test(location.href)) {
        return { kind: "player", url: normalizeSocialHref(location.href), page_url: location.href, title: cleanText(document.title) };
      }
      const tweet = el && el.closest ? el.closest("article[data-testid='tweet'], article") : null;
      if (tweet) {
        const link = tweet.querySelector("a[href*='/status/']");
        if (link) {
          const abs = toAbsUrl(link.getAttribute("href"));
          if (abs) return { kind: "player", url: abs, page_url: location.href, title: extractSocialTitle(tweet) };
        }
      }
      return null;
    }

    // Reddit feed
    if (isRedditHost(host)) {
      if (/\/comments\/[a-z0-9]+/i.test(location.href)) {
        return { kind: "player", url: location.href, page_url: location.href, title: cleanText(document.title) };
      }
      const post = el && el.closest ? el.closest("shreddit-post, article") : null;
      if (post) {
        const perma = post.getAttribute && post.getAttribute("permalink");
        if (perma) {
          const abs = toAbsUrl(perma);
          if (abs) return { kind: "player", url: abs, page_url: location.href, title: cleanText(post.getAttribute("post-title") || document.title) };
        }
        const link = post.querySelector("a[href*='/comments/']");
        if (link) {
          const abs = toAbsUrl(link.getAttribute("href"));
          if (abs) return { kind: "player", url: abs, page_url: location.href, title: extractSocialTitle(post) };
        }
      }
      return null;
    }

    return null;
  }

  function scanViewportZones() {
    const zones = [];
    const seenUrls = new Set();

    // 1. Visible video players (<video>)
    const videos = document.querySelectorAll("video");
    for (const v of videos) {
      const rect = v.getBoundingClientRect();
      if (!isVisibleRect(rect, 120, 75)) continue;

      let targetUrl = location.href;
      let kind = "player";
      let title = cleanText(document.title);
      let mediaSrc = "";

      // Guard against hover-preview <video> inside a thumbnail link (YouTube, Pornhub, XVideos, etc.)
      const ytPreview = v.closest("ytd-video-preview, #inline-player");
      const enclosingLink = v.closest("a[href]");
      if (ytPreview) {
        const previewLink = ytPreview.querySelector("a[href*='/watch?v='], a[href*='/shorts/']");
        if (previewLink) {
          targetUrl = toAbsUrl(previewLink.getAttribute("href")) || targetUrl;
          kind = "thumbnail";
          title = extractTitleFromContainer(ytPreview) || title;
        }
      } else if (enclosingLink) {
        const linkUrl = toAbsUrl(enclosingLink.getAttribute("href"));
        if (linkUrl && linkUrl !== location.href) {
          targetUrl = normalizeSocialHref(linkUrl);
          kind = "thumbnail";
          title = extractTitleFromContainer(enclosingLink.closest("article, [role='article'], li") || enclosingLink) || title;
        }
      }

      // Infinite-feed platforms (Instagram, Facebook, TikTok, X, Reddit)
      if (kind === "player" && isFeedHost(location.hostname)) {
        const resolved = resolveFeedPostFromElement(v);
        if (resolved) {
          targetUrl = resolved.url || targetUrl;
          kind = resolved.kind || kind;
          title = resolved.title || title;
        }
      }

      // Preserve direct HTTP(S) <video src> as Level-3 fallback WITHOUT overwriting page URL
      const srcAttr = v.currentSrc || v.getAttribute("src") || "";
      if (kind === "player" && srcAttr && !srcAttr.startsWith("blob:") && !srcAttr.startsWith("data:")) {
        const absSrc = toAbsUrl(srcAttr);
        if (absSrc) mediaSrc = absSrc;
      }

      const nr = normRect(rect);
      const dedupeKey = `${kind}:${targetUrl}:${Math.round(nr.nx * 50)}:${Math.round(nr.ny * 50)}`;
      if (seenUrls.has(dedupeKey)) continue;
      seenUrls.add(dedupeKey);

      const zoneObj = {
        id: `z_${zones.length}`,
        kind,
        is_playlist: isPlaylistUrl(targetUrl),
        url: targetUrl,
        page_url: location.href,
        title,
        ...nr,
      };
      if (mediaSrc) zoneObj.media_src = mediaSrc;
      const cardForPreview = enclosingLink
        ? enclosingLink.closest("article, [role='article'], li") || enclosingLink
        : v.closest("article, [role='article'], .player-container, #player-container");
      const preview = extractZonePreview(v, kind, targetUrl, cardForPreview);
      if (preview.preview_data_url) zoneObj.preview_data_url = preview.preview_data_url;
      if (preview.preview_url) zoneObj.preview_url = preview.preview_url;
      zoneObj.img_ready = preview.img_ready;
      zones.push(zoneObj);
    }

    // 2. Visible embedded video iframes (universal: known embeds OR allowfullscreen/autoplay)
    const iframes = document.querySelectorAll("iframe");
    for (const ifr of iframes) {
      const rect = ifr.getBoundingClientRect();
      if (!isVisibleRect(rect, 200, 110)) continue;
      const src = toAbsUrl(ifr.getAttribute("src") || "");
      if (!src) continue;
      if (/doubleclick|googlesyndication|adservice|adsystem|ads|banner|analytics|recaptcha|turnstile|hcaptcha|googletagmanager|disqus|cookiebot|onetrust|facebook\.com\/plugins\/like|platform\.twitter\.com\/widgets\/follow/i.test(src)) {
        continue;
      }
      const allowAttr = (ifr.getAttribute("allow") || "").toLowerCase();
      const looksLikePlayer =
        /youtube|vimeo|dailymotion|player|embed|video|xhamster|pornhub|xvideos|xnxx|youporn|redtube|spankbang|eporner|rumble|twitch|stream|arte/i.test(src) ||
        ifr.hasAttribute("allowfullscreen") ||
        /fullscreen|autoplay|picture-in-picture/.test(allowAttr);
      if (!looksLikePlayer) continue;

      const nr = normRect(rect);
      const ifrPreview = extractZonePreview(ifr, "iframe", src, null);
      const ifrZone = {
        id: `z_${zones.length}`,
        kind: "iframe",
        is_playlist: isPlaylistUrl(src),
        url: src,
        page_url: location.href,
        title: cleanText(ifr.getAttribute("title") || document.title),
        img_ready: false,
        ...nr,
      };
      if (ifrPreview.preview_url) ifrZone.preview_url = ifrPreview.preview_url;
      zones.push(ifrZone);
    }

    // 3. Clickable video thumbnails (known platforms + universal duration/preview heuristic)
    const anchors = document.querySelectorAll("a[href]");
    const seenThumbUrls = new Set();
    for (const a of anchors) {
      if (a.closest("#movie_player, .html5-video-player, .ytp-ce-element, .ytp-endscreen-content")) {
        continue;
      }
      const rawHref = a.getAttribute("href");
      const rawUrl = toAbsUrl(rawHref);
      if (!rawUrl) continue;

      // Prefer inner image/thumbnail rect if present
      const mediaChild = a.querySelector("img, video, picture, .thumb-image-container__image");
      const targetEl = mediaChild || a;
      const rect = targetEl.getBoundingClientRect();
      if (!isVisibleRect(rect, 100, 56)) continue;

      const isKnown = isLikelyVideoHref(rawUrl);
      const isHeur = !isKnown && isHeuristicVideoCard(a, rawUrl, rect);
      if (!isKnown && !isHeur) continue;

      const url = normalizeSocialHref(rawUrl);
      if (isSocialHost(location.hostname) && /\/reels\/audio\//i.test(url)) {
        continue;
      }

      // Normalize YouTube watch URL (drop timestamp t=)
      let keyUrl = url;
      try {
        const u = new URL(url);
        if (u.hostname.includes("youtube.com") && u.searchParams.has("v")) {
          keyUrl = `${u.origin}${u.pathname}?v=${u.searchParams.get("v")}`;
        }
      } catch {
        // keep url
      }
      if (seenThumbUrls.has(keyUrl)) continue;

      const card =
        a.closest(
          "ytd-rich-item-renderer, ytd-video-renderer, ytd-compact-video-renderer, ytd-grid-video-renderer, .thumb-list__item, .video-thumb, .video-card, article, [role='article'], li"
        ) || a;
      const title =
        extractTitleFromContainer(card) ||
        cleanText(a.getAttribute("title")) ||
        cleanText(a.textContent) ||
        "Vidéo";

      seenThumbUrls.add(keyUrl);
      const nr = normRect(rect);
      const tPreview = extractZonePreview(targetEl, "thumbnail", url, card);
      const tZone = {
        id: `z_${zones.length}`,
        kind: isPlaylistUrl(url) ? "playlist" : "thumbnail",
        is_playlist: isPlaylistUrl(url),
        url,
        page_url: location.href,
        title,
        img_ready: tPreview.img_ready,
        ...nr,
      };
      if (tPreview.preview_data_url) tZone.preview_data_url = tPreview.preview_data_url;
      if (tPreview.preview_url) tZone.preview_url = tPreview.preview_url;
      zones.push(tZone);

      if (zones.length >= 80) break;
    }

    return {
      viewportW: window.innerWidth || 1280,
      viewportH: window.innerHeight || 720,
      zones,
    };
  }

  function inspectPoint(normX, normY) {
    const x = Math.max(0, Math.min(window.innerWidth - 1, Math.round(normX * window.innerWidth)));
    const y = Math.max(0, Math.min(window.innerHeight - 1, Math.round(normY * window.innerHeight)));
    const stack = document.elementsFromPoint(x, y) || [];

    for (const el of stack) {
      if (!el || !el.tagName) continue;

      // Direct video tag
      if (el.tagName === "VIDEO") {
        // Hover-preview guard
        const enclosingLink = el.closest && el.closest("a[href]");
        if (enclosingLink) {
          const linkUrl = toAbsUrl(enclosingLink.getAttribute("href"));
          if (linkUrl && linkUrl !== location.href) {
            return {
              kind: "thumbnail",
              url: normalizeSocialHref(linkUrl),
              page_url: location.href,
              title: extractTitleFromContainer(enclosingLink.closest("article, [role='article'], li") || enclosingLink) || cleanText(document.title),
            };
          }
        }
        if (isFeedHost(location.hostname)) {
          const resolved = resolveFeedPostFromElement(el);
          if (resolved && resolved.url) {
            return { ...resolved, page_url: location.href };
          }
        }
        const src = el.currentSrc || el.getAttribute("src") || "";
        const absSrc = src && !src.startsWith("blob:") && !src.startsWith("data:") ? toAbsUrl(src) : "";
        const result = {
          kind: "player",
          url: location.href,
          page_url: location.href,
          title: cleanText(document.title),
        };
        if (absSrc) result.media_src = absSrc;
        return result;
      }

      // Direct iframe
      if (el.tagName === "IFRAME") {
        const src = toAbsUrl(el.getAttribute("src") || "");
        if (src) {
          return {
            kind: "iframe",
            url: src,
            page_url: location.href,
            title: cleanText(el.getAttribute("title") || document.title),
          };
        }
      }

      // Ancestor link pointing to a video
      const link = el.closest && el.closest("a[href]");
      if (link) {
        const rawUrl = toAbsUrl(link.getAttribute("href"));
        if (isLikelyVideoHref(rawUrl)) {
          const url = normalizeSocialHref(rawUrl);
          const card =
            link.closest(
              "ytd-rich-item-renderer, ytd-video-renderer, ytd-compact-video-renderer, .thumb-list__item, .video-thumb, article, [role='article']"
            ) || link;
          return {
            kind: isPlaylistUrl(url) ? "playlist" : "thumbnail",
            url,
            page_url: location.href,
            title: extractTitleFromContainer(card) || cleanText(link.textContent) || "Vidéo",
          };
        }
      }

      // Ancestor player container
      const dataUrl = el.closest && el.closest("[data-video-url], [data-mp4], [data-src]");
      if (dataUrl) {
        const raw =
          dataUrl.getAttribute("data-video-url") ||
          dataUrl.getAttribute("data-mp4") ||
          dataUrl.getAttribute("data-src");
        const abs = toAbsUrl(raw);
        if (abs) {
          return {
            kind: "player",
            url: abs,
            page_url: location.href,
            title: cleanText(document.title),
          };
        }
      }
    }

    // Fallback on infinite feeds: try enclosing post container before raw page URL
    if (isFeedHost(location.hostname) && stack.length > 0) {
      const resolved = resolveFeedPostFromElement(stack[0]);
      if (resolved && resolved.url) {
        return { ...resolved, page_url: location.href };
      }
    }

    // Fallback to current page URL so yt-dlp can still try resolving it
    return {
      kind: "point",
      url: location.href,
      page_url: location.href,
      title: cleanText(document.title),
    };
  }

  let lastContextElement = null;
  let lastContextAt = 0;

  document.addEventListener(
    "contextmenu",
    (ev) => {
      lastContextElement = ev.target || null;
      lastContextAt = Date.now();
    },
    { capture: true, passive: true }
  );

  function resolveContextTarget() {
    const el = lastContextElement && Date.now() - lastContextAt < 30000 ? lastContextElement : null;
    if (el) {
      let cur = el;
      for (let i = 0; i < 6 && cur && cur !== document.body; i++) {
        if (!cur.tagName) {
          cur = cur.parentElement;
          continue;
        }
        if (cur.tagName === "VIDEO") {
          const enclosingLink = cur.closest && cur.closest("a[href]");
          if (enclosingLink) {
            const linkUrl = toAbsUrl(enclosingLink.getAttribute("href"));
            if (linkUrl && linkUrl !== location.href) {
              return {
                kind: "thumbnail",
                url: normalizeSocialHref(linkUrl),
                page_url: location.href,
                title: extractTitleFromContainer(enclosingLink.closest("article, [role='article'], li") || enclosingLink) || cleanText(document.title),
              };
            }
          }
          if (isFeedHost(location.hostname)) {
            const resolved = resolveFeedPostFromElement(cur);
            if (resolved && resolved.url) {
              return { ...resolved, page_url: location.href };
            }
          }
          const src = cur.currentSrc || cur.getAttribute("src") || "";
          const absSrc = src && !src.startsWith("blob:") && !src.startsWith("data:") ? toAbsUrl(src) : "";
          const res = {
            kind: "player",
            url: location.href,
            page_url: location.href,
            title: cleanText(document.title),
          };
          if (absSrc) res.media_src = absSrc;
          return res;
        }
        if (cur.tagName === "IFRAME") {
          const src = toAbsUrl(cur.getAttribute("src") || "");
          if (src) {
            return {
              kind: "iframe",
              url: src,
              page_url: location.href,
              title: cleanText(cur.getAttribute("title") || document.title),
            };
          }
        }
        cur = cur.parentElement;
      }

      const link = el.closest && el.closest("a[href]");
      if (link) {
        const rawUrl = toAbsUrl(link.getAttribute("href"));
        if (isLikelyVideoHref(rawUrl)) {
          const url = normalizeSocialHref(rawUrl);
          const card =
            link.closest(
              "ytd-rich-item-renderer, ytd-video-renderer, ytd-compact-video-renderer, .thumb-list__item, .video-thumb, article, [role='article']"
            ) || link;
          return {
            kind: isPlaylistUrl(url) ? "playlist" : "thumbnail",
            url,
            page_url: location.href,
            title: extractTitleFromContainer(card) || cleanText(link.textContent) || cleanText(document.title),
          };
        }
      }

      const dataUrl = el.closest && el.closest("[data-video-url], [data-mp4], [data-src]");
      if (dataUrl) {
        const raw =
          dataUrl.getAttribute("data-video-url") ||
          dataUrl.getAttribute("data-mp4") ||
          dataUrl.getAttribute("data-src");
        const abs = toAbsUrl(raw);
        if (abs) {
          return {
            kind: "player",
            url: abs,
            page_url: location.href,
            title: cleanText(document.title),
          };
        }
      }

      if (isFeedHost(location.hostname)) {
        const resolved = resolveFeedPostFromElement(el);
        if (resolved && resolved.url) {
          return { ...resolved, page_url: location.href };
        }
      }
    }

    return {
      kind: "point",
      url: location.href,
      page_url: location.href,
      title: cleanText(document.title),
    };
  }

  function findScrollableContainer() {
    const docEl = document.scrollingElement || document.documentElement;
    if (docEl && docEl.scrollHeight > window.innerHeight + 60) {
      return window;
    }
    let best = null;
    let bestArea = 0;
    const candidates = document.querySelectorAll("main, [role='main'], div, section");
    for (const el of candidates) {
      if (el.scrollHeight <= el.clientHeight + 60) continue;
      const rect = el.getBoundingClientRect();
      if (rect.width < 300 || rect.height < 250) continue;
      try {
        const oy = window.getComputedStyle(el).overflowY;
        if (oy !== "auto" && oy !== "scroll") continue;
      } catch {
        continue;
      }
      const area = rect.width * rect.height;
      if (area > bestArea) {
        bestArea = area;
        best = el;
      }
    }
    return best || window;
  }

  async function scrollViewport(direction) {
    const target = findScrollableContainer();
    const delta = Math.round((window.innerHeight || 720) * 0.75);
    if (target === window) {
      if (direction === "top") {
        window.scrollTo({ top: 0, behavior: "instant" });
      } else {
        window.scrollBy({ top: direction === "up" ? -delta : delta, behavior: "instant" });
      }
    } else {
      if (direction === "top") {
        target.scrollTo({ top: 0, behavior: "instant" });
      } else {
        target.scrollBy({ top: direction === "up" ? -delta : delta, behavior: "instant" });
      }
    }
    await sleepMs(200);
    const scrollY = target === window ? window.scrollY || 0 : target.scrollTop || 0;
    return { ok: true, scrollY };
  }

  api.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    if (!msg || !msg.type) return;
    if (msg.type === "WEBASPI_PING") {
      sendResponse({ ok: true });
      return;
    }
    if (msg.type === "WEBASPI_SCAN_VIEWPORT") {
      sendResponse(scanViewportZones());
      return;
    }
    if (msg.type === "WEBASPI_PREPARE_AND_SCAN") {
      prepareAndScanViewport()
        .then((res) => sendResponse(res))
        .catch(() => sendResponse(scanViewportZones()));
      return true;
    }
    if (msg.type === "WEBASPI_INSPECT_POINT") {
      sendResponse(inspectPoint(msg.normX, msg.normY));
      return;
    }
    if (msg.type === "WEBASPI_RESOLVE_CONTEXT_TARGET") {
      sendResponse(resolveContextTarget());
      return;
    }
    if (msg.type === "WEBASPI_SCROLL_VIEWPORT") {
      scrollViewport(msg.direction || "down")
        .then((res) => sendResponse(res))
        .catch(() => sendResponse({ ok: false, scrollY: 0 }));
      return true;
    }
  });
})();
