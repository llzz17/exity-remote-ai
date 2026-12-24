(() => {
  "use strict";

  const token = new URLSearchParams(window.location.search).get("token") || "";
  const $ = (id) => document.getElementById(id);
  let state = null;
  let formInitialized = false;
let pairing = null;
let publicUrlValue = "";
  let timerHandle = null;
  let toastTimer = null;
  let revokeArmedUntil = 0;
  let pollInFlight = false;
  let settingsDirty = false;

  async function api(path, options = {}) {
    const headers = Object.assign({ "X-Exity-Token": token }, options.body ? { "Content-Type": "application/json" } : {});
    let response;
    try {
      response = await fetch(path, {
        method: options.method || "GET",
        headers,
        body: options.body ? JSON.stringify(options.body) : undefined,
        cache: "no-store",
      });
    } catch (err) {
      throw new Error("Нет связи с локальной панелью агента. Убедитесь, что агент запущен.");
    }
    let data = null;
    try { data = await response.json(); } catch (err) { data = null; }
    if (!response.ok) {
      const message = data && data.error ? data.error : "Ошибка запроса (" + response.status + ")";
      throw new Error(message);
    }
    return data || {};
  }

  function toast(message, type = "ok") {
    const el = $("toast");
    el.textContent = message;
    el.classList.remove("hidden", "error");
    if (type === "error") el.classList.add("error");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 3600);
  }

  function setChip(id, stateName, value) {
    const el = $(id);
    el.classList.remove("ok", "warn", "err");
    if (stateName) el.classList.add(stateName);
    el.querySelector(".chip-value").textContent = value;
  }

  function formatTime(ms) {
    const d = new Date(ms);
    return d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function shortUrl(url) {
    return String(url || "").replace(/^https?:\/\//, "").replace(/\/$/, "");
  }

  function renderState(next) {
    state = next;
    const relay = next.relay || {};
    const ai = next.ai || {};
    const pairingState = next.pairing || {};
    const remote = !!next.remoteEnabled;
    const phones = Number(next.phonesOnline || 0);

    if (relay.connected) setChip("chip-relay", "ok", "на связи");
    else setChip("chip-relay", "err", "нет связи");
    $("chip-relay").title = relay.lastError || relay.url || "";

    setChip("chip-remote", remote ? "ok" : "warn", remote ? "включён" : "выключен");
    setChip("chip-phone", phones > 0 ? "ok" : "", phones > 0 ? String(phones) : "нет");
    setChip("chip-ai", ai.configured ? "ok" : "warn", ai.configured ? "готов" : "не настроен");

    $("remote-toggle").setAttribute("aria-checked", remote ? "true" : "false");
    $("remote-toggle").disabled = false;
    $("phones-online").textContent = String(phones);
    $("relay-url").textContent = shortUrl(relay.url) || "—";
    $("relay-url").title = relay.url || "";
    const tunnel = next.tunnel || {};
    const publicUrl = next.publicUrl || relay.publicUrl || "";
    $("public-url").textContent = shortUrl(publicUrl) || "—";
    $("public-url").title = publicUrl || "";
    publicUrlValue = publicUrl || "";
    const tunnelBadge = $("tunnel-badge");
    if (tunnel.state === "running") {
      tunnelBadge.textContent = "туннель активен";
      tunnelBadge.className = "badge ok";
    } else if (tunnel.enabled && tunnel.state === "starting") {
      tunnelBadge.textContent = "запускается…";
      tunnelBadge.className = "badge warn";
    } else if (tunnel.enabled) {
      tunnelBadge.textContent = "недоступен";
      tunnelBadge.className = "badge warn";
    } else {
      tunnelBadge.textContent = "локальная сеть";
      tunnelBadge.className = "badge";
    }
    let tunnelHint;
    if (tunnel.state === "running") {
      tunnelHint = "Этот адрес открывает этот компьютер из любой сети по HTTPS. QR-код для телефона использует его автоматически.";
    } else if (tunnel.enabled && tunnel.state === "starting") {
      tunnelHint = "Запускаю защищённый туннель Cloudflare — через несколько секунд появится публичный HTTPS-адрес. QR-код можно готовить уже сейчас.";
    } else if (tunnel.enabled) {
      tunnelHint = "Публичный туннель не запустился" + (tunnel.error ? ": " + tunnel.error : "") + ". QR-код использует локальный адрес (только та же Wi-Fi сеть).";
    } else {
      tunnelHint = "Публичный доступ выключен. QR-код использует локальный адрес — телефон подключится только в той же Wi-Fi сети.";
    }
    $("tunnel-hint").textContent = tunnelHint;
    $("remote-description").textContent = remote
      ? "Ввод, экран, файлы и AI доступны только с привязанного телефона. Выключите переключатель, чтобы мгновенно заблокировать удалённое управление — включить его с телефона нельзя."
      : "Удалённый доступ выключен: агент не передаёт экран и игнорирует ввод, файлы и команды AI. Включить доступ можно только здесь, на компьютере.";

    const badge = $("ai-badge");
    badge.textContent = ai.configured ? "готов" : "не настроен";
    badge.classList.toggle("ok", !!ai.configured);
    badge.classList.toggle("warn", !ai.configured);

    if (!formInitialized) {
      $("deepseek-model").value = ai.model || "deepseek-chat";
      $("workspace-dir").value = ai.workspace || "";
      const keyInput = $("deepseek-key");
      keyInput.placeholder = ai.configured ? "Ключ сохранён — оставьте поле пустым, чтобы не менять" : "sk-…";
      formInitialized = true;
    } else if (!settingsDirty) {
      if (document.activeElement !== $("workspace-dir")) $("workspace-dir").value = ai.workspace || $("workspace-dir").value;
      if (document.activeElement !== $("deepseek-model")) $("deepseek-model").value = ai.model || $("deepseek-model").value;
    }
    if (ai.configured) {
      $("deepseek-key").placeholder = "Ключ сохранён — оставьте поле пустым, чтобы не менять";
    }

    if (pairingState.active && pairingState.url && pairingState.qrDataUrl) {
      if (!pairing || pairing.url !== pairingState.url) {
        showPairing({
          url: pairingState.url,
          qrDataUrl: pairingState.qrDataUrl,
          expiresAt: pairingState.expiresAt,
          warning: pairingState.warning || "",
        });
      }
    } else if (pairing && Date.now() >= Number(pairing.expiresAt || 0)) {
      hidePairing();
    }
  }

  function showPairing(data) {
    pairing = data;
    $("pairing-empty").classList.add("hidden");
    $("pairing-result").classList.remove("hidden");
    $("pairing-error").classList.add("hidden");
    $("qr-image").src = data.qrDataUrl;
    const warning = $("pairing-warning");
    let warningText = data.warning || "";
    try {
      const host = new URL(data.url).hostname.toLowerCase();
      $("pairing-url-host").textContent = host;
      if (host === "localhost" || host === "127.0.0.1" || host === "::1" || host === "[::1]") {
        warningText = (warningText ? warningText + " " : "") +
          "QR-код ведёт на localhost (" + host + ") — телефон не сможет его открыть. Убедитесь, что служба на этом ПК обновлена и туннель активен, и подготовьте привязку заново.";
      }
    } catch (e) {
      $("pairing-url-host").textContent = "—";
    }
    if (warningText) {
      warning.textContent = warningText;
      warning.classList.remove("hidden");
    } else {
      warning.classList.add("hidden");
      warning.textContent = "";
    }
    $("copy-hint").textContent = "";
    updateTimer();
    if (timerHandle) clearInterval(timerHandle);
    timerHandle = setInterval(updateTimer, 500);
  }

  function hidePairing() {
    pairing = null;
    $("pairing-result").classList.add("hidden");
    $("pairing-empty").classList.remove("hidden");
    $("pairing-spinner").classList.add("hidden");
    $("pairing-button").disabled = false;
    $("pairing-button-text").textContent = "Подготовить привязку телефона по QR-коду";
    if (timerHandle) { clearInterval(timerHandle); timerHandle = null; }
  }

  function updateTimer() {
    if (!pairing) return;
    const left = Math.max(0, Math.ceil((Number(pairing.expiresAt) - Date.now()) / 1000));
    const mm = String(Math.floor(left / 60)).padStart(2, "0");
    const ss = String(left % 60).padStart(2, "0");
    const timer = $("pairing-timer");
    timer.textContent = left > 0 ? mm + ":" + ss : "истёк";
    timer.classList.toggle("expiring", left <= 60);
    if (left <= 0) {
      hidePairing();
      refreshState();
    }
  }

  async function refreshState() {
    if (pollInFlight) return;
    pollInFlight = true;
    try {
      renderState(await api("/api/state"));
    } catch (err) {
      setChip("chip-relay", "err", "панель недоступна");
    } finally {
      pollInFlight = false;
    }
  }

  async function onPreparePairing() {
    const button = $("pairing-button");
    const errorBox = $("pairing-error");
    errorBox.classList.add("hidden");
    button.disabled = true;
    $("pairing-spinner").classList.remove("hidden");
    $("pairing-button-text").textContent = "Готовлю QR-код…";
    try {
      const data = await api("/api/pairing/start", { method: "POST", body: {} });
      if (!data.ok) throw new Error(data.error || "Не удалось подготовить привязку");
      showPairing(data);
      $("pairing-spinner").classList.add("hidden");
      $("pairing-button").disabled = false;
      $("pairing-button-text").textContent = "Подготовить привязку телефона по QR-коду";
    } catch (err) {
      errorBox.textContent = err.message || "Не удалось подготовить привязку";
      errorBox.classList.remove("hidden");
      $("pairing-spinner").classList.add("hidden");
      $("pairing-button").disabled = false;
      $("pairing-button-text").textContent = "Подготовить привязку телефона по QR-коду";
    }
  }

  async function onCopyLink() {
    if (!pairing) return;
    try {
      await navigator.clipboard.writeText(pairing.url);
      $("copy-hint").textContent = "Ссылка скопирована";
    } catch (err) {
      const area = document.createElement("textarea");
      area.value = pairing.url;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      document.body.removeChild(area);
      $("copy-hint").textContent = ok ? "Ссылка скопирована" : "Скопируйте вручную из адресной строки";
    }
  }

  async function onCopyPublicUrl() {
    if (!publicUrlValue) return;
    const button = $("copy-public-url");
    let ok = false;
    try {
      await navigator.clipboard.writeText(publicUrlValue);
      ok = true;
    } catch (err) {
      const area = document.createElement("textarea");
      area.value = publicUrlValue;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      document.body.removeChild(area);
    }
    button.textContent = ok ? "Скопировано" : "Не удалось";
    setTimeout(() => { button.textContent = "Скопировать"; }, 1600);
  }

  async function onRemoteToggle() {
    if (!state) return;
    const button = $("remote-toggle");
    const target = !state.remoteEnabled;
    button.disabled = true;
    try {
      const data = await api("/api/remote/toggle", { method: "POST", body: { enabled: target } });
      toast(target ? "Удалённый доступ включён" : "Удалённый доступ выключен");
      renderState(await api("/api/state"));
      loadAudit();
      return data;
    } catch (err) {
      toast(err.message || "Не удалось переключить доступ", "error");
      button.disabled = false;
    }
  }

  async function onRevoke() {
    const button = $("revoke-button");
    const now = Date.now();
    if (now > revokeArmedUntil) {
      revokeArmedUntil = now + 4500;
      button.textContent = "Нажмите ещё раз, чтобы отозвать все телефоны";
      setTimeout(() => {
        if (Date.now() >= revokeArmedUntil) button.textContent = "Отозвать доступ всех телефонов";
      }, 4600);
      return;
    }
    revokeArmedUntil = 0;
    button.disabled = true;
    try {
      const data = await api("/api/phones/revoke", { method: "POST", body: {} });
      toast("Доступ отозван: " + (data.revoked || 0) + " устр.");
      await refreshState();
      loadAudit();
    } catch (err) {
      toast(err.message || "Не удалось отозвать доступ", "error");
    } finally {
      button.disabled = false;
      button.textContent = "Отозвать доступ всех телефонов";
    }
  }

  async function onSaveSettings(event) {
    event.preventDefault();
    const hint = $("settings-hint");
    const button = $("save-settings-button");
    hint.textContent = "";
    hint.className = "form-hint";
    const apiKey = $("deepseek-key").value.trim();
    const model = $("deepseek-model").value.trim();
    const workspace = $("workspace-dir").value.trim();
    const payload = {};
    if (apiKey) payload.deepseekApiKey = apiKey;
    if (model) payload.deepseekModel = model;
    if (workspace) payload.workspaceDir = workspace;
    if (!Object.keys(payload).length) {
      hint.textContent = "Нет изменений для сохранения.";
      hint.classList.add("err");
      return;
    }
    button.disabled = true;
    try {
      await api("/api/settings", { method: "POST", body: payload });
      $("deepseek-key").value = "";
      settingsDirty = false;
      hint.textContent = "Настройки сохранены";
      hint.classList.add("ok");
      toast("Настройки DeepSeek сохранены");
      await refreshState();
      loadAudit();
    } catch (err) {
      hint.textContent = err.message || "Не удалось сохранить настройки";
      hint.classList.add("err");
    } finally {
      button.disabled = false;
    }
  }

  async function loadAudit() {
    const list = $("audit-list");
    try {
      const data = await api("/api/audit?limit=30");
      const entries = Array.isArray(data.entries) ? data.entries : [];
      list.textContent = "";
      if (!entries.length) {
        const li = document.createElement("li");
        li.className = "audit-empty";
        li.textContent = "Записей пока нет.";
        list.appendChild(li);
        return;
      }
      for (const entry of entries) {
        const li = document.createElement("li");
        li.className = "audit-item";
        const time = document.createElement("span");
        time.className = "audit-time";
        time.textContent = entry.ts ? formatTime(entry.ts) : "—";
        const summary = document.createElement("span");
        summary.className = "audit-summary";
        const kind = document.createElement("span");
        kind.className = "audit-kind";
        kind.textContent = entry.kind || "event";
        summary.appendChild(kind);
        summary.appendChild(document.createTextNode(entry.summary || ""));
        li.appendChild(time);
        li.appendChild(summary);
        list.appendChild(li);
      }
    } catch (err) {
      list.textContent = "";
      const li = document.createElement("li");
      li.className = "audit-empty";
      li.textContent = "Не удалось загрузить журнал.";
      list.appendChild(li);
    }
  }

  function bind() {
    $("pairing-button").addEventListener("click", onPreparePairing);
    $("copy-link-btn").addEventListener("click", onCopyLink);
    $("copy-public-url").addEventListener("click", onCopyPublicUrl);
    $("remote-toggle").addEventListener("click", onRemoteToggle);
    $("revoke-button").addEventListener("click", onRevoke);
    $("settings-form").addEventListener("submit", onSaveSettings);
    $("audit-refresh").addEventListener("click", loadAudit);
    for (const id of ["deepseek-key", "deepseek-model", "workspace-dir"]) {
      $(id).addEventListener("input", () => { settingsDirty = true; });
    }
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) { refreshState(); }
    });
  }

  if (!token) {
    document.body.innerHTML = "";
    const box = document.createElement("div");
    box.style.cssText = "max-width:560px;margin:12vh auto;padding:32px;border:1px solid #333;border-radius:20px;font-family:system-ui;color:#f3f6f7;background:#0d0f12";
    const h = document.createElement("h1");
    h.textContent = "Нужен токен локальной панели";
    const p = document.createElement("p");
    p.textContent = "Откройте панель через иконку EXITY в системном трее или перезапустите агент и скопируйте ссылку из консоли.";
    box.appendChild(h);
    box.appendChild(p);
    document.body.appendChild(box);
    return;
  }

  bind();
  refreshState();
  loadAudit();
  setInterval(() => { if (!document.hidden) refreshState(); }, 2000);
})();
