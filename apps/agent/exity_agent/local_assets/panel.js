(() => {
  "use strict";

  const token = new URLSearchParams(window.location.search).get("token") || "";
  const $ = (id) => document.getElementById(id);
  let state = null;
  let workspaceInitialized = false;
let pairing = null;
let publicUrlValue = "";
  let timerHandle = null;
  let toastTimer = null;
  let revokeArmedUntil = 0;
  let pollInFlight = false;
  let workspaceDirty = false;
  let providersSignature = "";
  let editingProviderId = "";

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
    $("chip-ai").title = (ai.provider || "AI") + (ai.model ? " · " + ai.model : "");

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

    $("ai-active-summary").textContent = ai.provider
      ? "Активный провайдер: " + ai.provider + (ai.model ? " · модель " + ai.model : "") +
        (ai.configured ? "" : " (не настроен — укажите API-ключ для публичного сервиса или локальный адрес)") +
        ". Подключайте любые OpenAI-совместимые нейросети: DeepSeek, OpenAI, OpenRouter, Groq, Together, а также локальные Ollama / LM Studio / vLLM по IP."
      : "Подключайте любые OpenAI-совместимые нейросети: DeepSeek, OpenAI, OpenRouter, Groq, Together, а также локальные Ollama / LM Studio / vLLM по IP в вашей сети.";
    renderProviders(Array.isArray(ai.providers) ? ai.providers : []);
    if (!workspaceInitialized) {
      $("workspace-dir").value = ai.workspace || "";
      workspaceInitialized = true;
    } else if (!workspaceDirty) {
      if (document.activeElement !== $("workspace-dir")) $("workspace-dir").value = ai.workspace || $("workspace-dir").value;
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

  function providerButton(label, onClick, extraClass) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn-small btn-ghost" + (extraClass ? " " + extraClass : "");
    button.textContent = label;
    button.addEventListener("click", onClick);
    return button;
  }

  function renderProviders(providers) {
    const signature = JSON.stringify(providers.map((p) => [
      p.id, p.name, p.baseUrl, p.model, !!p.hasKey, !!p.active, !!p.configured, !!p.local,
    ]));
    if (editingProviderId && !providers.some((p) => p.id === editingProviderId)) resetProviderForm();
    if (signature === providersSignature) return;
    providersSignature = signature;
    const list = $("ai-providers-list");
    list.textContent = "";
    if (!providers.length) {
      const li = document.createElement("li");
      li.className = "audit-empty";
      li.textContent = "Провайдеры пока не добавлены.";
      list.appendChild(li);
      return;
    }
    for (const provider of providers) {
      const li = document.createElement("li");
      li.className = "audit-item";
      li.style.gridTemplateColumns = "minmax(0, 1fr)";
      li.style.gap = "8px";

      const head = document.createElement("div");
      head.style.cssText = "display:flex;align-items:center;gap:8px;flex-wrap:wrap;";
      const name = document.createElement("strong");
      name.textContent = provider.name || provider.id || "AI";
      head.appendChild(name);
      if (provider.active) {
        const activeBadge = document.createElement("span");
        activeBadge.className = "badge ok";
        activeBadge.textContent = "активный";
        head.appendChild(activeBadge);
      }
      if (provider.hasKey) {
        const keyBadge = document.createElement("span");
        keyBadge.className = "badge";
        keyBadge.textContent = "ключ сохранён";
        head.appendChild(keyBadge);
      } else if (provider.local) {
        const localBadge = document.createElement("span");
        localBadge.className = "badge";
        localBadge.textContent = "локальный, без ключа";
        head.appendChild(localBadge);
      }
      if (!provider.configured) {
        const notBadge = document.createElement("span");
        notBadge.className = "badge warn";
        notBadge.textContent = "не настроен";
        head.appendChild(notBadge);
      }
      li.appendChild(head);

      const meta = document.createElement("div");
      meta.className = "audit-summary";
      meta.textContent = (provider.model || "—") + " · " + (provider.baseUrl || "—");
      li.appendChild(meta);

      const actions = document.createElement("div");
      actions.style.cssText = "display:flex;gap:6px;flex-wrap:wrap;margin-top:2px;";
      if (!provider.active) actions.appendChild(providerButton("Сделать активным", () => onActivateProvider(provider)));
      actions.appendChild(providerButton("Проверить", () => onTestProvider(provider)));
      actions.appendChild(providerButton("Изменить", () => startEditProvider(provider)));
      actions.appendChild(providerButton("Удалить", () => onDeleteProvider(provider), "danger-ghost"));
      li.appendChild(actions);

      list.appendChild(li);
    }
  }

  function startEditProvider(provider) {
    editingProviderId = provider.id;
    $("ai-provider-id").value = provider.id;
    $("ai-provider-name").value = provider.name || "";
    $("ai-provider-url").value = provider.baseUrl || "";
    $("ai-provider-model").value = provider.model || "";
    $("ai-provider-key").value = "";
    $("ai-provider-key").placeholder = provider.hasKey
      ? "Ключ сохранён — оставьте пустым, чтобы не менять"
      : (provider.local ? "Локальный сервер — можно оставить пустым" : "sk-…");
    $("ai-form-title").textContent = "Изменить провайдера: " + (provider.name || provider.id);
    $("ai-save-button").textContent = "Сохранить";
    $("ai-cancel-edit").classList.remove("hidden");
    $("ai-clear-key").checked = false;
    $("ai-clear-key-row").classList.toggle("hidden", !provider.hasKey);
    $("ai-test-result").classList.add("hidden");
    $("settings-hint").textContent = "";
    $("settings-hint").className = "form-hint";
    $("ai-provider-name").focus();
  }

  function resetProviderForm() {
    editingProviderId = "";
    $("ai-provider-id").value = "";
    $("ai-provider-name").value = "";
    $("ai-provider-url").value = "";
    $("ai-provider-model").value = "";
    $("ai-provider-key").value = "";
    $("ai-provider-key").placeholder = "sk-… (для локальных серверов можно пусто)";
    $("ai-form-title").textContent = "Добавить провайдера";
    $("ai-save-button").textContent = "Добавить и сделать активным";
    $("ai-cancel-edit").classList.add("hidden");
    $("ai-clear-key-row").classList.add("hidden");
    $("ai-clear-key").checked = false;
  }

  function showTestResult(result, label) {
    const box = $("ai-test-result");
    box.classList.remove("hidden");
    box.className = "alert";
    box.style.color = "";
    box.style.borderColor = "";
    box.style.background = "";
    const prefix = label ? "Проверка «" + label + "»: " : "Проверка: ";
    if (result && result.ok) {
      const models = Array.isArray(result.models) ? result.models : [];
      box.textContent = prefix + "подключение успешно" +
        (models.length ? ". Модели: " + models.join(", ") : ". Сервер ответил, список моделей пуст.");
      box.style.color = "#b9f7cf";
      box.style.borderColor = "rgba(110, 240, 160, 0.3)";
      box.style.background = "rgba(110, 240, 160, 0.08)";
    } else {
      box.textContent = prefix + "не удалось подключиться — " + ((result && result.error) || "неизвестная ошибка");
      box.classList.add("error");
    }
  }

  async function onSaveSettings(event) {
    event.preventDefault();
    const hint = $("settings-hint");
    const button = $("ai-save-button");
    hint.textContent = "";
    hint.className = "form-hint";
    const id = $("ai-provider-id").value.trim();
    const name = $("ai-provider-name").value.trim();
    const baseUrl = $("ai-provider-url").value.trim();
    const model = $("ai-provider-model").value.trim();
    const apiKey = $("ai-provider-key").value.trim();
    const clearKey = $("ai-clear-key").checked;
    if (!baseUrl) {
      hint.textContent = "Укажите адрес API (IP или URL).";
      hint.classList.add("err");
      return;
    }
    if (!model) {
      hint.textContent = "Укажите модель.";
      hint.classList.add("err");
      return;
    }
    const payload = { name: name, baseUrl: baseUrl, model: model };
    if (apiKey) payload.apiKey = apiKey;
    button.disabled = true;
    try {
      if (id) {
        payload.id = id;
        if (clearKey) payload.clearApiKey = true;
        await api("/api/ai/providers/update", { method: "POST", body: payload });
        toast("Провайдер сохранён");
      } else {
        payload.activate = true;
        await api("/api/ai/providers", { method: "POST", body: payload });
        toast("Провайдер добавлен и сделан активным");
      }
      resetProviderForm();
      hint.textContent = "Сохранено";
      hint.classList.add("ok");
      renderState(await api("/api/state"));
      loadAudit();
    } catch (err) {
      hint.textContent = err.message || "Не удалось сохранить провайдера";
      hint.classList.add("err");
    } finally {
      button.disabled = false;
    }
  }

  async function onSaveWorkspace(event) {
    event.preventDefault();
    const hint = $("workspace-hint");
    hint.textContent = "";
    hint.className = "form-hint";
    const workspace = $("workspace-dir").value.trim();
    if (!workspace) {
      hint.textContent = "Укажите рабочую папку.";
      hint.classList.add("err");
      return;
    }
    const button = $("save-workspace-button");
    button.disabled = true;
    try {
      await api("/api/settings", { method: "POST", body: { workspaceDir: workspace } });
      workspaceDirty = false;
      hint.textContent = "Сохранено";
      hint.classList.add("ok");
      toast("Рабочая папка сохранена");
      renderState(await api("/api/state"));
      loadAudit();
    } catch (err) {
      hint.textContent = err.message || "Не удалось сохранить рабочую папку";
      hint.classList.add("err");
    } finally {
      button.disabled = false;
    }
  }

  async function onActivateProvider(provider) {
    try {
      await api("/api/ai/providers/activate", { method: "POST", body: { id: provider.id } });
      toast("Активный провайдер: " + (provider.name || provider.id));
      $("ai-test-result").classList.add("hidden");
      renderState(await api("/api/state"));
      loadAudit();
    } catch (err) {
      toast(err.message || "Не удалось переключить провайдера", "error");
    }
  }

  async function onDeleteProvider(provider) {
    const label = provider.name || provider.id;
    if (!window.confirm("Удалить провайдера «" + label + "»?")) return;
    try {
      await api("/api/ai/providers/delete", { method: "POST", body: { id: provider.id } });
      if (editingProviderId === provider.id) resetProviderForm();
      toast("Провайдер удалён");
      $("ai-test-result").classList.add("hidden");
      renderState(await api("/api/state"));
      loadAudit();
    } catch (err) {
      toast(err.message || "Не удалось удалить провайдера", "error");
    }
  }

  async function onTestProvider(provider) {
    const label = provider.name || provider.baseUrl || provider.id;
    const box = $("ai-test-result");
    box.classList.remove("hidden");
    box.className = "alert";
    box.style.color = "";
    box.style.borderColor = "";
    box.style.background = "";
    box.textContent = "Проверяю подключение «" + label + "»…";
    try {
      const result = await api("/api/ai/providers/test", { method: "POST", body: { id: provider.id } });
      showTestResult(result, label);
      loadAudit();
    } catch (err) {
      showTestResult({ ok: false, error: err.message || "ошибка запроса" }, label);
    }
  }

  async function onTestForm() {
    const id = $("ai-provider-id").value.trim();
    const baseUrl = $("ai-provider-url").value.trim();
    const apiKey = $("ai-provider-key").value.trim();
    const label = $("ai-provider-name").value.trim() || baseUrl || id;
    if (!baseUrl && !id) {
      showTestResult({ ok: false, error: "Укажите адрес API (IP или URL)." }, "");
      return;
    }
    const payload = {};
    if (id) payload.id = id;
    if (baseUrl) payload.baseUrl = baseUrl;
    if (apiKey) payload.apiKey = apiKey;
    const button = $("ai-test-button");
    const oldText = button.textContent;
    button.disabled = true;
    button.textContent = "Проверяю…";
    try {
      const result = await api("/api/ai/providers/test", { method: "POST", body: payload });
      showTestResult(result, label);
      loadAudit();
    } catch (err) {
      showTestResult({ ok: false, error: err.message || "ошибка запроса" }, label);
    } finally {
      button.disabled = false;
      button.textContent = oldText;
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
    $("workspace-form").addEventListener("submit", onSaveWorkspace);
    $("ai-cancel-edit").addEventListener("click", () => {
      resetProviderForm();
      $("settings-hint").textContent = "";
      $("settings-hint").className = "form-hint";
    });
    $("ai-test-button").addEventListener("click", onTestForm);
    $("audit-refresh").addEventListener("click", loadAudit);
    $("workspace-dir").addEventListener("input", () => { workspaceDirty = true; });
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
