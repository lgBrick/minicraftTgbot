function getTg() {
  return (window.Telegram && window.Telegram.WebApp) ? window.Telegram.WebApp : null;
}

function applyTelegramChrome() {
  const app = getTg();
  if (app) {
    try { app.ready(); } catch (_) {}
    try { app.expand(); } catch (_) {}
    const isLight = app.colorScheme === "light";
    document.documentElement.setAttribute("data-theme", isLight ? "light" : "dark");
    if (typeof app.setHeaderColor === "function") {
      try { app.setHeaderColor(isLight ? "#f5f3ee" : "#0e0f11"); } catch (_) {}
    }
    if (typeof app.setBackgroundColor === "function") {
      try { app.setBackgroundColor(isLight ? "#f5f3ee" : "#0e0f11"); } catch (_) {}
    }
    return;
  }
  // Fallback: определить светлую/тёмную тему из hash (если telegram.org не загрузился)
  try {
    const hashParams = new URLSearchParams(window.location.hash.replace(/^#/, ""));
    const rawTheme = hashParams.get("tgWebAppThemeParams");
    if (rawTheme) {
      const theme = JSON.parse(rawTheme);
      const hex = (theme.bg_color || "").replace("#", "");
      if (hex.length === 6) {
        const r = parseInt(hex.slice(0, 2), 16);
        const g = parseInt(hex.slice(2, 4), 16);
        const b = parseInt(hex.slice(4, 6), 16);
        const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
        document.documentElement.setAttribute("data-theme", lum > 0.6 ? "light" : "dark");
      }
    }
  } catch (_) {}
}

applyTelegramChrome();
window.addEventListener("load", applyTelegramChrome);

const state = {
  overview: null,
  selectedChatIds: new Set(),
  selectedDayIndex: 13,
  activeTab: "overview",
  busy: false,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatNumber(n) {
  return Number(n || 0).toLocaleString("ru-RU");
}

function formatBytes(bytes) {
  const b = Number(bytes || 0);
  if (b < 1024) return `${b} Б`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} КБ`;
  return `${(b / (1024 * 1024)).toFixed(2)} МБ`;
}

function formatDateTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatShortDay(dateStr) {
  if (!dateStr) return "—";
  const parts = dateStr.split("-");
  return parts.length === 3 ? `${parts[2]}.${parts[1]}` : dateStr;
}

function chatTypeLabel(type) {
  const map = {
    supergroup: "Супергруппа",
    group: "Группа",
    private: "Личный чат",
    channel: "Канал",
  };
  return map[type] || "Чат";
}

function haptic(kind = "light") {
  try {
    const app = getTg();
    if (app && app.HapticFeedback) {
      if (kind === "success" || kind === "error" || kind === "warning") {
        app.HapticFeedback.notificationOccurred(kind);
      } else {
        app.HapticFeedback.impactOccurred(kind);
      }
    }
  } catch (_) {}
}

let toastTimer = null;
function showToast(msg, type = "") {
  const el = $("toast");
  el.textContent = msg;
  el.className = "toast show" + (type ? ` ${type}` : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.className = "toast";
  }, 2800);
}

function askConfirm(message) {
  return new Promise((resolve) => {
    const app = getTg();
    if (app && typeof app.showConfirm === "function") {
      try {
        app.showConfirm(message, (ok) => resolve(Boolean(ok)));
        return;
      } catch (_) {}
    }
    resolve(window.confirm(message));
  });
}

function getInitData() {
  // 1. Официальный объект Telegram.WebApp (если telegram-web-app.js загрузился)
  const app = getTg();
  if (app && app.initData) {
    try { sessionStorage.setItem("tg_init_data", app.initData); } catch (_) {}
    return app.initData;
  }

  // 2. Прямое чтение из URL hash #tgWebAppData=... (работает даже если telegram.org недоступен в РФ)
  try {
    const hashRaw = window.location.hash.replace(/^#/, "");
    if (hashRaw) {
      const fromHash = new URLSearchParams(hashRaw).get("tgWebAppData");
      if (fromHash) {
        try { sessionStorage.setItem("tg_init_data", fromHash); } catch (_) {}
        return fromHash;
      }
    }
  } catch (_) {}

  // 3. Резерв: из search query (на случай клиентов, передающих в ?)
  try {
    const fromSearch = new URLSearchParams(window.location.search).get("tgWebAppData");
    if (fromSearch) {
      try { sessionStorage.setItem("tg_init_data", fromSearch); } catch (_) {}
      return fromSearch;
    }
  } catch (_) {}

  // 4. Кэш текущей вкладки
  try {
    return sessionStorage.getItem("tg_init_data") || "";
  } catch (_) {
    return "";
  }
}

function getApiUrl(action) {
  const qs = new URLSearchParams(window.location.search);
  const customApi = (qs.get("api") || "").trim();
  if (customApi) {
    const sep = customApi.includes("?") ? "&" : "?";
    return `${customApi}${sep}action=${encodeURIComponent(action)}`;
  }
  if (window.location.hostname.endsWith("functions.yandexcloud.net")) {
    return `${window.location.origin}${window.location.pathname}?action=${encodeURIComponent(action)}`;
  }
  return `/api/index.py?action=${encodeURIComponent(action)}`;
}

async function apiFetch(url, options = {}) {
  const headers = Object.assign(
    { "X-Telegram-Init-Data": getInitData() },
    options.headers || {}
  );
  if (options.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const resp = await fetch(url, Object.assign({}, options, { headers }));
  const rawText = await resp.text();
  let data = null;
  try {
    data = rawText ? JSON.parse(rawText) : null;
  } catch (_) {
    const snippet = rawText.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim().slice(0, 180);
    data = { ok: false, error: `HTTP ${resp.status}${snippet ? `: ${snippet}` : ""}` };
  }
  if (!data) {
    data = { ok: false, error: `HTTP ${resp.status}: пустой ответ от сервера` };
  } else if ((!resp.ok || !data.ok) && !data.error) {
    data.error = `HTTP ${resp.status}: ${rawText.slice(0, 160)}`;
  }
  return { ok: resp.ok, status: resp.status, data };
}

function showAuthError(title, text, kind = "lock") {
  $("loadingView").classList.add("hidden");
  $("appView").classList.add("hidden");
  $("stickyBar").classList.add("hidden");
  const svg = $("authErrorSvg");
  if (kind === "warn") {
    svg.innerHTML = `<path d="M12 9v4"></path><path d="M12 17h.01"></path><path d="M10.3 3.9 2.4 18a2 2 0 0 0 1.7 3h15.8a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z"></path>`;
  } else {
    svg.innerHTML = `<rect x="4" y="11" width="16" height="9" rx="2"></rect><path d="M8 11V7a4 4 0 0 1 8 0v4"></path>`;
  }
  $("authErrorTitle").textContent = title;
  $("authErrorText").textContent = text;
  $("authErrorView").classList.remove("hidden");
}

function setBusy(flag) {
  state.busy = flag;
  $("refreshBtn").disabled = flag;
  $("refreshIcon").className = flag ? "spin" : "";
  $("deleteSelectedBtn").disabled = flag;
  $("clearAllBtn").disabled = flag;
}

function renderBalance(balance) {
  const badge = $("balanceStatusBadge");
  const body = $("balanceBody");
  if (!balance || !balance.ok) {
    badge.className = "status-line err";
    badge.innerHTML = `<span class="status-dot"></span><span>Ошибка API</span>`;
    body.innerHTML = `<p class="inline-error">${escapeHtml(balance?.error || "Не удалось получить баланс")}</p>`;
    return;
  }

  badge.className = balance.is_available ? "status-line ok" : "status-line err";
  badge.innerHTML = `<span class="status-dot"></span><span>${balance.is_available ? "Доступен" : "Недоступен"}</span>`;

  const list = balance.balances || [];
  if (!list.length) {
    body.innerHTML = `<p class="footnote" style="margin-top:0;">Нет данных о балансе.</p>`;
    return;
  }

  body.innerHTML = list.map((b, idx) => {
    const cur = escapeHtml(b.currency || "USD");
    const sym = cur === "USD" ? "$" : cur === "CNY" ? "¥" : "";
    const total = escapeHtml(b.total_balance ?? "0.00");
    const granted = escapeHtml(b.granted_balance ?? "0.00");
    const topped = escapeHtml(b.topped_up_balance ?? "0.00");
    return `
      <div style="margin-top: ${idx > 0 ? "18px" : "0"};">
        <div class="hero-figure">${sym}${total}${sym ? "" : `<span class="hero-unit">${cur}</span>`}</div>
        <div class="ledger">
          <div class="ledger-row">
            <span class="ledger-key">Пополнено</span>
            <span class="ledger-val">${sym}${topped}${sym ? "" : ` ${cur}`}</span>
          </div>
          <div class="ledger-row">
            <span class="ledger-key">Бонусный остаток</span>
            <span class="ledger-val">${sym}${granted}${sym ? "" : ` ${cur}`}</span>
          </div>
        </div>
      </div>
    `;
  }).join("");
}

function renderOverview(data) {
  $("updatedAt").textContent = formatDateTime(data.generated_at);
  renderBalance(data.balance);

  const db = data.db;
  $("chatsTabCount").textContent = String(db.chat_count);
  $("dbChats").textContent = formatNumber(db.chat_count);
  $("dbMessages").textContent = formatNumber(db.total_messages);
  $("dbPolls").textContent = formatNumber(db.total_polls);
  $("dbBytesLabel").textContent = formatBytes(db.total_bytes);

  const pct = Number(db.used_percent || 0);
  $("dbPercentLabel").textContent = `${pct < 0.01 && pct > 0 ? "<0.01" : pct.toFixed(pct >= 1 ? 1 : 2)}%`;
  const fill = $("dbProgressFill");
  fill.style.width = `${Math.min(100, pct > 0 ? Math.max(2, pct) : 0)}%`;
  fill.className = "meter-fill" + (pct >= 85 ? " danger" : "");

  const notes = [`Голосов в опросах: ${formatNumber(db.total_votes)}.`];
  if (db.orphan_polls_count > 0) {
    notes.push(`Опросов без привязки к чату: ${db.orphan_polls_count} (${formatBytes(db.orphan_polls_bytes)}).`);
  }
  notes.push("Объём рассчитан по размеру значений ключей в Redis.");
  $("dbNote").textContent = notes.join(" ");

  const u = data.usage.total;
  $("requestsBadge").textContent = `${formatNumber(u.requests)} запр.`;
  $("usageTotalTokens").textContent = formatNumber(u.total);
  $("usagePrompt").textContent = formatNumber(u.prompt);
  $("usageCompletion").textContent = formatNumber(u.completion);
  $("usageHit").textContent = formatNumber(u.hit);
  $("usageMiss").textContent = formatNumber(u.miss);
  $("cacheRateLabel").textContent = `${u.cache_hit_rate}%`;
  $("cacheRateFill").style.width = `${Math.min(100, u.cache_hit_rate || 0)}%`;

  renderDailyChart(data.usage.daily || []);
}

function renderDailyChart(daily) {
  const container = $("dailyChart");
  if (!daily.length) {
    container.innerHTML = "";
    return;
  }
  const maxTokens = Math.max(1, ...daily.map((d) => d.total || 0));
  $("chartStartLabel").textContent = formatShortDay(daily[0].date);
  $("chartEndLabel").textContent = formatShortDay(daily[daily.length - 1].date);

  if (state.selectedDayIndex >= daily.length) state.selectedDayIndex = daily.length - 1;

  container.innerHTML = daily.map((d, idx) => {
    const h = d.total > 0 ? Math.max(10, Math.round((d.total / maxTokens) * 100)) : 4;
    const barCls = ["chart-bar", d.total > 0 ? "has-data" : ""].filter(Boolean).join(" ");
    const colCls = ["chart-col", idx === state.selectedDayIndex ? "selected" : ""].filter(Boolean).join(" ");
    const label = `${formatShortDay(d.date)}: ${formatNumber(d.total)} токенов`;
    return `<button type="button" class="${colCls}" data-day-idx="${idx}" aria-label="${escapeHtml(label)}"><span class="${barCls}" style="height:${h}%"></span></button>`;
  }).join("");

  container.querySelectorAll(".chart-col").forEach((el) => {
    el.addEventListener("click", () => {
      state.selectedDayIndex = Number(el.dataset.dayIdx);
      haptic("light");
      renderDailyChart(daily);
    });
  });

  const cur = daily[state.selectedDayIndex];
  if (cur) {
    $("chartDetail").innerHTML = `
      <div class="readout-item">
        <div class="readout-k">Дата</div>
        <div class="readout-v">${escapeHtml(formatShortDay(cur.date))}</div>
      </div>
      <div class="readout-item">
        <div class="readout-k">Токены</div>
        <div class="readout-v">${formatNumber(cur.total)}</div>
      </div>
      <div class="readout-item">
        <div class="readout-k">Запросы</div>
        <div class="readout-v">${formatNumber(cur.requests)}</div>
      </div>
      <div class="readout-item">
        <div class="readout-k">Кэш</div>
        <div class="readout-v">${cur.cache_hit_rate}%</div>
      </div>
    `;
  }
}

function getFilteredChats() {
  const chats = state.overview ? state.overview.chats || [] : [];
  const q = $("searchInput").value.trim().toLowerCase();
  if (!q) return chats;
  return chats.filter((c) => {
    return (
      String(c.title || "").toLowerCase().includes(q) ||
      String(c.username || "").toLowerCase().includes(q) ||
      String(c.chat_id_str || "").toLowerCase().includes(q)
    );
  });
}

function updateStickyBar() {
  const chats = state.overview ? state.overview.chats || [] : [];
  const selected = chats.filter((c) => state.selectedChatIds.has(c.chat_id_str));
  const bar = $("stickyBar");
  if (state.activeTab === "chats" && selected.length > 0) {
    const sumBytes = selected.reduce((acc, c) => acc + Number(c.total_bytes || 0), 0);
    $("selectedCountLabel").textContent = String(selected.length);
    $("selectedSizeLabel").textContent = formatBytes(sumBytes);
    bar.classList.remove("hidden");
  } else {
    bar.classList.add("hidden");
  }
}

function renderChats() {
  const filtered = getFilteredChats();
  $("chatsSummaryRight").textContent = `${filtered.length} шт.`;

  const allSelected = filtered.length > 0 && filtered.every((c) => state.selectedChatIds.has(c.chat_id_str));
  $("selectAllCheckbox").checked = allSelected;

  const listEl = $("chatsList");
  if (!filtered.length) {
    listEl.innerHTML = `<div class="empty-row">Подходящих чатов не найдено.</div>`;
    updateStickyBar();
    return;
  }

  listEl.innerHTML = filtered.map((c) => {
    const cid = escapeHtml(c.chat_id_str);
    const isSel = state.selectedChatIds.has(c.chat_id_str);
    const pctDb = Number(c.percent_of_db || 0).toFixed(1);
    const lastActive = c.last_active ? escapeHtml(formatDateTime(c.last_active)) : "";
    return `
      <article class="chat-row ${isSel ? "selected" : ""}" data-chat-card="${cid}">
        <div class="chat-main">
          <input type="checkbox" class="check-input chat-checkbox" data-cid="${cid}" ${isSel ? "checked" : ""} aria-label="Выбрать чат ${escapeHtml(c.title)}" />
          <div class="chat-body">
            <div class="chat-title-line">
              <span class="chat-title">${escapeHtml(c.title)}</span>
              <span class="chat-size">${formatBytes(c.total_bytes)}</span>
            </div>
            <div class="chat-sub-line">
              <div class="chat-id-group">
                <span>${escapeHtml(chatTypeLabel(c.type))}</span>
                <span class="mono">${cid}</span>
                ${lastActive ? `<span>${lastActive}</span>` : ""}
              </div>
              <span class="mono">${pctDb}% БД</span>
            </div>
          </div>
        </div>
        <div class="chat-metrics-line">
          <div class="chat-stats-nums">
            <span><strong>${formatNumber(c.messages_count)}</strong> сообщ.</span>
            ${c.polls_count > 0 ? `<span><strong>${formatNumber(c.polls_count)}</strong> опр. (${formatNumber(c.votes_count)} гол.)</span>` : ""}
            ${c.usage && c.usage.total > 0 ? `<span><strong>${formatNumber(c.usage.total)}</strong> ток.</span>` : ""}
          </div>
          <button type="button" class="btn-ghost-danger single-delete-btn" data-cid="${cid}" data-title="${escapeHtml(c.title)}">
            Очистить
          </button>
        </div>
      </article>
    `;
  }).join("");

  listEl.querySelectorAll(".chat-checkbox").forEach((cb) => {
    cb.addEventListener("change", () => {
      const cid = cb.dataset.cid;
      if (cb.checked) state.selectedChatIds.add(cid);
      else state.selectedChatIds.delete(cid);
      haptic("light");
      renderChats();
    });
  });

  listEl.querySelectorAll(".single-delete-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const cid = btn.dataset.cid;
      const title = btn.dataset.title;
      const clearUsage = $("clearSelectedUsageCheckbox").checked;
      const ok = await askConfirm(
        `Удалить все данные чата «${title}» (ID ${cid})?` +
        (clearUsage ? "\nСтатистика токенов этого чата тоже будет сброшена." : "")
      );
      if (!ok) return;
      await runDelete("selected", [cid], clearUsage);
    });
  });

  updateStickyBar();
}

async function runDelete(mode, chatIds, clearUsage) {
  if (state.busy) return;
  setBusy(true);
  try {
    const res = await apiFetch(getApiUrl("delete_chats"), {
      method: "POST",
      body: JSON.stringify({ mode, chat_ids: chatIds, clear_usage: clearUsage }),
    });
    if (res.status === 401 || res.status === 403) {
      showAuthError("Доступ закрыт", res.data?.error || "Нет прав доступа");
      return;
    }
    if (!res.ok || !res.data?.ok) {
      haptic("error");
      showToast(res.data?.error || "Ошибка удаления", "error");
      return;
    }
    haptic("success");
    const d = res.data;
    showToast(
      `Удалено: чатов ${d.deleted_chats}, опросов ${d.deleted_polls}, ключей ${d.deleted_keys}`,
      "success"
    );
    state.selectedChatIds.clear();
    await loadOverview(true);
  } catch (e) {
    haptic("error");
    showToast("Сетевая ошибка при удалении", "error");
  } finally {
    setBusy(false);
  }
}

async function loadOverview(silent = false) {
  if (!getInitData()) {
    const hasSdk = Boolean(getTg());
    const hasHash = Boolean(window.location.hash && window.location.hash.includes("tgWebApp"));
    showAuthError(
      "Откройте через Telegram",
      `Для проверки подписи создателя запускайте панель прямо из лички с ботом командой /admin. (SDK: ${hasSdk ? "ok" : "нет"}, hash: ${hasHash ? "да" : "нет"})`
    );
    return;
  }
  if (!silent) setBusy(true);
  try {
    const res = await apiFetch(getApiUrl("overview"));
    if (res.status === 401 || res.status === 403) {
      showAuthError("Доступ закрыт", res.data?.error || "Нет прав доступа");
      return;
    }
    if (!res.ok || !res.data?.ok) {
      if (!state.overview) {
        showAuthError("Ошибка загрузки", res.data?.error || "Не удалось получить статистику", "warn");
      } else {
        showToast(res.data?.error || "Ошибка обновления", "error");
      }
      return;
    }

    state.overview = res.data;
    const validIds = new Set((res.data.chats || []).map((c) => c.chat_id_str));
    for (const id of Array.from(state.selectedChatIds)) {
      if (!validIds.has(id)) state.selectedChatIds.delete(id);
    }

    $("loadingView").classList.add("hidden");
    $("authErrorView").classList.add("hidden");
    $("appView").classList.remove("hidden");

    renderOverview(res.data);
    renderChats();
  } catch (e) {
    if (!state.overview) {
      showAuthError("Нет связи с сервером", "Проверьте подключение и повторите запрос.", "warn");
    } else {
      showToast("Не удалось обновить данные", "error");
    }
  } finally {
    if (!silent) setBusy(false);
  }
}

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const tab = btn.dataset.tab;
    state.activeTab = tab;
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
    $("tab-overview").classList.toggle("hidden", tab !== "overview");
    $("tab-chats").classList.toggle("hidden", tab !== "chats");
    haptic("light");
    updateStickyBar();
  });
});

$("refreshBtn").addEventListener("click", () => {
  haptic("light");
  loadOverview(false);
});

$("retryBtn").addEventListener("click", () => loadOverview(false));
$("searchInput").addEventListener("input", () => renderChats());

$("selectAllCheckbox").addEventListener("change", (e) => {
  const filtered = getFilteredChats();
  if (e.target.checked) {
    filtered.forEach((c) => state.selectedChatIds.add(c.chat_id_str));
  } else {
    filtered.forEach((c) => state.selectedChatIds.delete(c.chat_id_str));
  }
  haptic("light");
  renderChats();
});

$("deleteSelectedBtn").addEventListener("click", async () => {
  const ids = Array.from(state.selectedChatIds);
  if (!ids.length) return;
  const clearUsage = $("clearSelectedUsageCheckbox").checked;
  const ok = await askConfirm(
    `Удалить все данные для ${ids.length} выбранных чатов?` +
    (clearUsage ? "\nИх статистика токенов также будет удалена." : "")
  );
  if (!ok) return;
  await runDelete("selected", ids, clearUsage);
});

$("clearAllBtn").addEventListener("click", async () => {
  const clearUsage = $("clearAllUsageCheckbox").checked;
  const ok1 = await askConfirm(
    "Очистить ВСЮ базу данных (все чаты, истории, метаданные и опросы)?" +
    (clearUsage ? "\nВся статистика токенов тоже будет сброшена." : "")
  );
  if (!ok1) return;
  const ok2 = await askConfirm("Точно удалить всё без возможности восстановления?");
  if (!ok2) return;
  await runDelete("all", [], clearUsage);
});

loadOverview(false);
