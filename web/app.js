(() => {
  "use strict";

  let tg = window.Telegram?.WebApp;
  const launchData = new URLSearchParams(window.location.hash.slice(1)).get("tgWebAppData");
  const state = {
    initData: tg?.initData || launchData || "",
    botUsername: "",
    currentScreen: "home",
    collectionOffset: 0,
    collectionTotal: 0,
    collectionItems: [],
    profile: null,
    loading: false,
  };

  const $ = (selector) => document.querySelector(selector);
  const $$ = (selector) => Array.from(document.querySelectorAll(selector));

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[char]);
  }

  function money(value) {
    const number = Number(value || 0);
    return new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 }).format(number) + " $";
  }

  function rarityLabel(code) {
    return ({ common: "Обычная", uncommon: "Необычная", rare: "Редкая", epic: "Эпическая", legendary: "Легендарная" })[code] || "Находка";
  }

  function toast(message) {
    const node = $("#toast");
    node.textContent = message;
    node.classList.add("visible");
    window.clearTimeout(toast.timer);
    toast.timer = window.setTimeout(() => node.classList.remove("visible"), 2600);
  }

  async function api(path, options = {}) {
    if (!state.initData) throw new Error("Открой Mini App через кнопку в Telegram — сессия не найдена.");
    const response = await fetch(path, {
      ...options,
      signal: AbortSignal.timeout(15000),
      headers: {
        "Authorization": `tma ${state.initData}`,
        ...(options.headers || {}),
      },
    });
    if (response.status === 401) throw new Error("Сессия Telegram устарела. Закрой Mini App и открой его заново из бота.");
    if (!response.ok) {
      let detail = "Сервис временно недоступен. Попробуй ещё раз.";
      try { detail = (await response.json()).detail || detail; } catch (_) { /* keep safe generic text */ }
      throw new Error(detail);
    }
    return response.json();
  }

  function captureCard(item) {
    const title = `${item.brand || "Неизвестная марка"} ${item.model || "Неизвестная модель"}${item.generation ? ` · ${item.generation}` : ""}`;
    const image = item.photo_url
      ? `<div class="capture-image placeholder" data-photo-url="${escapeHtml(item.photo_url)}" aria-label="Загружаем фото">🚘</div>`
      : `<div class="capture-image placeholder" aria-label="Фото недоступно">🚘</div>`;
    return `<article class="capture-card">
      ${image}
      <div class="capture-info">
        <strong class="capture-title" title="${escapeHtml(title)}">${escapeHtml(title)}</strong>
        <div class="capture-meta"><span>${escapeHtml(money(item.price_usd))}</span><span>+${Number(item.points || 0)} pts</span></div>
        <span class="rarity rarity-${escapeHtml(item.rarity || "common")}">${escapeHtml(rarityLabel(item.rarity))}</span>
      </div>
    </article>`;
  }

  function emptyState(message) {
    return `<div class="empty-state">${escapeHtml(message)}</div>`;
  }

  async function hydrateImages(root) {
    const placeholders = Array.from(root.querySelectorAll("[data-photo-url]"));
    await Promise.all(placeholders.map(async (placeholder) => {
      const url = placeholder.dataset.photoUrl;
      try {
        const response = await fetch(url, {
          headers: { "Authorization": `tma ${state.initData}` },
          signal: AbortSignal.timeout(15000),
        });
        if (!response.ok) throw new Error("image_unavailable");
        const blob = await response.blob();
        if (!blob.type.startsWith("image/")) throw new Error("invalid_image_type");
        const image = document.createElement("img");
        image.className = "capture-image";
        image.loading = "lazy";
        image.alt = "Фотография автомобиля";
        image.src = URL.createObjectURL(blob);
        placeholder.replaceWith(image);
      } catch (_) {
        placeholder.textContent = "Фото недоступно";
        placeholder.setAttribute("aria-label", "Фото недоступно");
      }
    }));
  }

  function showScreen(name) {
    state.currentScreen = name;
    $$(".screen").forEach((screen) => screen.classList.toggle("active", screen.dataset.screen === name));
    $$(".nav-item").forEach((button) => button.classList.toggle("active", button.dataset.go === name));
    $("#error-panel").classList.add("hidden");
    window.scrollTo({ top: 0, behavior: "smooth" });
    // Refresh on every tab visit so a result delivered by the worker is visible
    // immediately when the player returns from the bot chat.
    if (name === "home") loadHome().catch(showError);
    if (name === "collection") loadCollection(true).catch(showError);
    if (name === "leaderboard") loadLeaderboard().catch(showError);
    if (name === "profile") loadProfile().catch(showError);
  }

  function openBotChat() {
    if (!state.botUsername) {
      toast("Не удалось определить адрес бота. Открой чат Car Hunt вручную.");
      return;
    }
    const link = `https://t.me/${encodeURIComponent(state.botUsername)}`;
    if (tg?.openTelegramLink) tg.openTelegramLink(link);
    else window.location.href = link;
  }

  function showError(error) {
    const message = error?.name === "TimeoutError" || error?.name === "AbortError"
      ? "Сервер долго не отвечает. Нажми «Повторить»."
      : error instanceof Error ? error.message : "Неизвестная ошибка.";
    $("#error-message").textContent = message;
    $("#error-panel").classList.remove("hidden");
    toast(message);
  }

  async function loadMeta() {
    try {
      const response = await fetch("/api/meta", { signal: AbortSignal.timeout(8000) });
      if (response.ok) state.botUsername = (await response.json()).bot_username || "";
    } catch (_) { /* Bot button will show a helpful fallback. */ }
  }

  async function loadHome() {
    const data = await api("/api/profile");
    state.profile = data;
    $("#home-name").textContent = (data.user?.display_name || "охотник").split(" ")[0];
    $("#home-points").textContent = Number(data.total_points || 0).toLocaleString("ru-RU");
    $("#home-rank").textContent = data.rank ? `#${data.rank}` : "—";
    $("#home-captures").textContent = Number(data.capture_count || 0).toLocaleString("ru-RU");
    $("#home-models").textContent = Number(data.distinct_models || 0).toLocaleString("ru-RU");
    const recent = data.recent_captures || [];
    $("#home-recent").innerHTML = recent.length ? recent.slice(0, 2).map(captureCard).join("") : emptyState("Пока нет находок. Добавь первый автомобиль в свою коллекцию.");
    await hydrateImages($("#home-recent"));
  }

  async function loadCollection(reset = false) {
    if (reset) {
      state.collectionOffset = 0;
      state.collectionItems = [];
    }
    const data = await api(`/api/collection?limit=12&offset=${state.collectionOffset}`);
    state.collectionTotal = Number(data.total || 0);
    state.collectionItems = reset ? data.items : state.collectionItems.concat(data.items || []);
    $("#collection-count").textContent = `${state.collectionTotal} ${plural(state.collectionTotal, ["находка", "находки", "находок"])} в коллекции`;
    $("#collection-grid").innerHTML = state.collectionItems.length
      ? state.collectionItems.map(captureCard).join("")
      : emptyState("Коллекция пока пуста. Отправь первое фото автомобиля в чат с ботом.");
    await hydrateImages($("#collection-grid"));
    state.collectionOffset = state.collectionItems.length;
    $("#collection-more").classList.toggle("hidden", state.collectionOffset >= state.collectionTotal);
  }

  async function loadLeaderboard() {
    const data = await api("/api/leaderboard");
    const rows = data.items || [];
    $("#leaderboard-list").innerHTML = rows.length ? rows.map((row) => {
      const medal = ({ 1: "🥇", 2: "🥈", 3: "🥉" })[row.place];
      const place = medal || row.place;
      const initials = String(row.display_name || "CH").trim().split(/\s+/).slice(0, 2).map((part) => part[0] || "").join("").toUpperCase();
      return `<div class="leader-row"><div class="leader-place ${row.place <= 3 ? "top" : ""}">${place}</div><div class="leader-avatar">${escapeHtml(initials || "CH")}</div><div class="leader-person"><strong>${escapeHtml(row.display_name)}</strong><small>${row.username ? `@${escapeHtml(row.username)}` : "Игрок Car Hunt"}</small></div><div class="leader-points">${Number(row.total_points || 0).toLocaleString("ru-RU")} pts</div></div>`;
    }).join("") : emptyState("Рейтинг пока пуст. Будь первым!");
    const me = data.me;
    if (me && me.place > 10) {
      $("#my-rank-card").innerHTML = `Твоё место: <strong>#${me.place}</strong> · ${Number(me.total_points || 0).toLocaleString("ru-RU")} очков`;
      $("#my-rank-card").classList.remove("hidden");
    } else {
      $("#my-rank-card").classList.add("hidden");
    }
  }

  async function loadProfile() {
    const data = await api("/api/profile");
    state.profile = data;
    $("#profile-name").textContent = data.user?.display_name || "Игрок Car Hunt";
    $("#profile-username").textContent = data.user?.username ? `@${data.user.username}` : "Участник Car Hunt";
    $("#profile-rank").textContent = data.rank ? `#${data.rank}` : "—";
    $("#profile-points").textContent = Number(data.total_points || 0).toLocaleString("ru-RU");
    $("#profile-captures").textContent = Number(data.capture_count || 0).toLocaleString("ru-RU");
    $("#profile-models").textContent = Number(data.distinct_models || 0).toLocaleString("ru-RU");
    const cards = [];
    if (data.most_expensive) cards.push(highlight("💰", "САМЫЙ ДОРОГОЙ", data.most_expensive, money(data.most_expensive.price_usd)));
    if (data.rarest_capture) cards.push(highlight("💎", "САМАЯ РЕДКАЯ НАХОДКА", data.rarest_capture, rarityLabel(data.rarest_capture.rarity)));
    $("#profile-highlights").innerHTML = cards.length ? cards.join("") : emptyState("Личные рекорды появятся после первой найденной машины.");
  }

  function highlight(icon, label, item, detail) {
    const title = `${item.brand || ""} ${item.model || ""}${item.generation ? ` · ${item.generation}` : ""}`.trim();
    return `<article class="highlight-card"><div class="highlight-icon">${icon}</div><div class="highlight-copy"><small>${label}</small><strong>${escapeHtml(title || "Автомобиль")}</strong><span>${escapeHtml(detail)}</span></div></article>`;
  }

  function plural(count, forms) {
    const n = Math.abs(count) % 100;
    const last = n % 10;
    if (n > 10 && n < 20) return forms[2];
    if (last > 1 && last < 5) return forms[1];
    if (last === 1) return forms[0];
    return forms[2];
  }

  function setupTelegram() {
    tg = window.Telegram?.WebApp;
    if (tg) {
      state.initData = tg.initData || state.initData;
      tg.ready?.();
      tg.expand?.();
      try {
        const fullscreenRequest = tg.requestFullscreen?.();
        fullscreenRequest?.catch?.(() => {});
      } catch (_) { /* Older Telegram clients. */ }
      try { tg.setHeaderColor?.("#0a0d13"); tg.setBackgroundColor?.("#0a0d13"); } catch (_) { /* Optional SDK methods. */ }
    }
  }

  async function initialize() {
    if (tg || window.Telegram?.WebApp) setupTelegram();
    else $("#telegram-sdk").addEventListener("load", () => {
      const hadInitData = Boolean(state.initData);
      setupTelegram();
      if (!hadInitData && state.initData) refreshCurrent().catch(showError);
    }, { once: true });
    $$("[data-go]").forEach((button) => button.addEventListener("click", () => showScreen(button.dataset.go)));
    $("#add-photo-home").addEventListener("click", openBotChat);
    $("#add-photo-collection").addEventListener("click", openBotChat);
    $("#collection-more").addEventListener("click", () => loadCollection(false).catch(showError));
    $("#retry-button").addEventListener("click", () => refreshCurrent().catch(showError));
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) refreshCurrent().catch(showError);
    });
    void loadMeta();
    try {
      await loadHome();
    } catch (error) {
      showError(error);
    }
  }

  async function refreshCurrent() {
    $("#error-panel").classList.add("hidden");
    if (state.currentScreen === "home") await loadHome();
    else if (state.currentScreen === "collection") await loadCollection(true);
    else if (state.currentScreen === "leaderboard") await loadLeaderboard();
    else await loadProfile();
  }

  document.addEventListener("DOMContentLoaded", initialize);
})();
