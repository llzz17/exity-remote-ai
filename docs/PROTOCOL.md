# EXITY REMOTE AI — протокол (v1)

Все имена полей и типы в этом документе — источник истины для агента, relay и мобильного PWA.

> Туннель Cloudflare и служба Windows не меняют протокол E2E и WebSocket relay: они влияют только на публичный адрес в QR-ссылке и на локальное состояние панели (§6, §7). Формат сообщений §2–§5 остаётся прежним.

## 1. HTTP API relay

Базовый URL: `http(s)://<relay>`.

| Метод | Путь | Авторизация | Тело | Ответ |
|---|---|---|---|---|
| GET | `/api/health` | — | — | `200 {ok:true, service:"exity-relay", version:"1.0.0"}` |
| POST | `/api/devices/register` | — | `{deviceId, token, name}` | `200 {ok:true, deviceId, name}`; `409` если `deviceId` занят другим токеном |
| POST | `/api/devices/{deviceId}/pairing` | `Authorization: Bearer <deviceToken>` | `{pairId, proof, ttlSeconds?}` | `201 {ok:true, pairId, expiresAt}` (epoch ms; TTL 600 с по умолчанию, диапазон 120–1800) |
| POST | `/api/pairing/claim` | — | `{pairId, proof}` | `200 {ok:true, phoneToken, phoneId, deviceId, deviceName}`; `404 {ok:false, error:"pairing_invalid"}` |
| DELETE | `/api/devices/{deviceId}/phones` | `Authorization: Bearer <deviceToken>` | — | `200 {ok:true, revoked:N}` |
| WS | `/ws` | первое сообщение `auth` | см. §2 | — |

Ограничения: `deviceId` 8–64 символа `[A-Za-z0-9_-]`, `token`/`phoneToken` 16–256 символов `[A-Za-z0-9_-]`, `name` до 64 символов, `pairId` 8–64 символа `[A-Za-z0-9_-]`, `proof` 16–128 символов `[A-Za-z0-9_-]`. Ошибки: `{ok:false, error:"<код>", message?:"<текст>"}`.

Привязка действует до `expiresAt` и допускает несколько claim (для установки PWA на iOS и Android) — каждый claim создаёт новый `phoneToken`. После `expiresAt` claim возвращает 404. `DELETE .../phones` отзывает все токены телефонов устройства и принудительно закрывает их WebSocket-сессии.

## 2. WebSocket relay

URL: `ws(s)://<relay>/ws`. Максимальный размер сообщения — 4 МиБ. Первое сообщение от клиента (в течение 10 с):

```json
{"type":"auth","role":"agent","deviceId":"<id>","token":"<deviceToken|phoneToken>"}
```

Успех (relay → клиент):

```json
{"type":"auth_ok","role":"agent","deviceId":"<id>","connectionId":"<id>","agentOnline":true,"phonesOnline":1}
```

Ошибка: `{"type":"auth_error","error":"unauthorized"}` и закрытие с кодом 4401.

Изменение присутствия (relay → все подключённые к устройству):

```json
{"type":"presence","agentOnline":true,"phonesOnline":2}
```

Данные (клиент → relay), только зашифрованный конверт:

```json
{"type":"data","payload":{"n":"<base64url nonce>","c":"<base64url ciphertext+tag>"}}
```

Relay пересылает это противоположной стороне (agent ↔ mobile), добавляя `from` (роль отправителя):

```json
{"type":"data","from":"mobile","payload":{"n":"…","c":"…"}}
```

Бинарные кадры: только `agent → relay → mobile`. Агент отправляет бинарное WS-сообщение `nonce(12) || ciphertext+tag`; relay пересылает его как бинарное сообщение всем mobile-подключениям этого устройства (при переполнении очереди кадр отбрасывается). Бинарные сообщения от mobile relay игнорирует.

Relay не знает E2E-ключей и не может расшифровать `payload` и бинарные кадры.

## 3. Сквозное шифрование

- `K` — 32 байта (`e2e_key`, base64url в QR как `k`).
- `deviceId` — строка из QR (`d`).
- AES-256-GCM, nonce — 12 случайных байт; тег — 16 байт в конце ciphertext.
- JSON: AAD = UTF-8 `exity-remote-ai/json/v1/<deviceId>`; конверт `{n: b64url(nonce), c: b64url(ciphertext||tag)}`; plaintext — UTF-8 JSON объекта сообщения.
- Бинарный кадр: AAD = UTF-8 `exity-remote-ai/frame/v1/<deviceId>`; сообщение = `nonce(12) || ciphertext||tag`; plaintext = `uint32_be(len(headerJson)) || headerJson(UTF-8) || payloadBytes`.
- Base64url — без padding (`=`).

## 4. Привязка (детали)

- `pairSecret` — base64url(16 случайных байт), `pairId` — 16 случайных байт в hex (32 символа).
- `proof = base64url(SHA-256(UTF-8("exity-pair-v1:" + pairSecret)))`.
- Relay хранит `SHA-256(proof)` для `pairId`; при claim сравнивает хэш присланного proof.
- QR-ссылка: `<public_relay_url>/#pair=<base64url(JSON)>`, где JSON:
  `{"v":1,"d":deviceId,"p":pairId,"s":pairSecret,"k":e2eKeyB64url,"n":deviceName}`.
- Мобильный клиент после `POST /api/pairing/claim` сохраняет `{deviceId, deviceName, e2eKey, phoneToken, phoneId}` в `localStorage` и очищает `#pair=…` из адресной строки.

## 5. Сообщения внутри E2E (JSON)

Все сообщения — объекты с полем `t`. Неизвестные `t` игнорируются. Время `ts` — epoch ms. Строковые лимиты: `requestId` ≤ 64 символов.

### 5.1 Сессия

| Направление | `t` | Поля |
|---|---|---|
| mobile → agent | `client_hello` | `{t, protocol:1, client?:string}` |
| agent → mobile | `hello` | `{t:"hello", protocol:1, deviceId, deviceName, version, os, screen:{width,height}, remoteEnabled:boolean, ai:{configured:boolean, model:string, provider:string, providerId:string, workspace:string}, stream:{active:boolean}}` |
| agent → mobile | `status` | `{t:"status", remoteEnabled, screen:{width,height}, ai:{configured, model, provider, providerId, busy, workspace}, stream:{active:boolean, fps?:number, requestedFps?:number, width?:number, height?:number, quality?:number, requestedQuality?:number, requestedWidth?:number, requestedHeight?:number, resolutionScale?:number}}` |
| mobile → agent | `ping` | `{t:"ping", ts}` |
| agent → mobile | `pong` | `{t:"pong", ts, serverTs}` |
| agent → mobile | `error` | `{t:"error", requestId?, code, message}` |

После `client_hello` агент отправляет `hello`, `status` и `chat_history` (только этому телефону). `status` также транслируется при изменениях (стрим, remoteEnabled, AI busy, настройки). `chat_history` отправляется всем телефонам после изменений истории (`ai_clear` и т.п.) или конкретному при `client_hello`.

### 5.2 Экран

mobile → agent:

- `stream_start`: `{t, requestId?, maxWidth:number, maxHeight:number, quality?:number, maxFps?:number, ackFlow?:boolean}`. Агент ограничивает: ширина 320–1920, высота 240–1200, quality 40–85 (по умолчанию 58; JPEG-энкодер принимает 30–85), maxFps 1–60 (по умолчанию 14). `ackFlow: true` (новый мобильный клиент) включает ack-window flow control (ниже); старые клиенты поле не шлют и работают как раньше — без подтверждений. Новый `stream_start` сбрасывает адаптацию: эффективные `fps`/`quality` снова равны запрошенным, масштаб разрешения — 1.0 (полные запрошенные размеры), серии «плохо/хорошо» обнуляются, счётчики кадров/ack'ов сбрасываются. Актуальный мобильный клиент **всегда запрашивает 30 FPS** (профилей 60 FPS больше нет) и выбирает профиль по адресу страницы: LAN/localhost — `maxFps: 30`, `quality: 62`, запрос 936×800 (16:9 → 936×526 на iPhone 13); `*.trycloudflare.com` — фиксированный `maxFps: 30`, `quality: 58`, `maxWidth: 800`, `maxHeight: 450` (800×450, не зависит от вьюпорта).
- `stream_stop`: `{t}`. Останавливает поток и сбрасывает счётчики кадров/ack'ов.
- `stream_feedback`: `{t, recvFps:number, rttMs?:number, targetFps?:number}` примерно раз в секунду.
- `stream_ack`: `{t:"stream_ack", n:number}` — кумулятивное число принятых кадров текущего потока, шлёт новый клиент при `ackFlow: true` примерно 10 раз/с (первый кадр подтверждается сразу; дальнейшие кадры объединяются в одно сообщение с последним `n`; если `n` не изменился, сообщение не шлётся). Счётчик у клиента начинается с 1 и сбрасывается на новом `stream_start`/`stream_stop`; агент сбрасывает свои счётчики кадров/ack'ов на новом `stream_start`.

Адаптация потока по `stream_feedback`:

- **Профили.** «Лёгкий» — запрошенный `maxFps ≤ 30` (все актуальные клиенты: 30 FPS; туннель — 800×450, q58; LAN — 936×526, q62): эффективный FPS **не меняется вообще** (остаётся ровно запрошенным), адаптируются качество JPEG (база — запрошенное, пол 40; 62→…→40 в LAN, 58→…→40 в туннеле), а затем масштаб разрешения. LAN/localhost с запрошенным `maxFps > 30` — только обратная совместимость старых клиентов: эффективный FPS идёт по лестнице 60→50→40→30 (пол 30; ступени 24/15 убраны) и восстанавливается обратно к запрошенному. Для запрошенных 45/55: 45→40→30, 55→50→40→30.
- **Пороги.** «Плохо» — `recvFps < 0.85 × эффективный FPS` (для 30 FPS это < 25.5: 24 FPS уже плохо, 26 — нейтрально, 28–30 — хорошо; для старых 60 FPS — < 51); либо `rttMs > 1200` вместе с `recvFps < 0.9 × эффективный FPS`. Джиттер RTT туннеля (250–350 мс) сам по себе причиной снижения не является. «Хорошо» — `recvFps ≥ 0.9 × эффективный FPS` (для 30 FPS — ≥ 27) и `rttMs < 800` (если RTT не передан — достаточно `recvFps`). Нейтральная зона гистерезиса 0.85–0.9 (25.5–27 при 30 FPS) и отзывы без `recvFps` — настройки не меняются, серии сбрасываются.
- **Разрешение.** Масштабы `1.0 → 0.75 → 0.6 → 0.45` от запрошенных `maxWidth×maxHeight`; эффективный размер = чётное `round(запрошенное × масштаб)`, минимум 480×270, не больше запрошенного (если запрошено меньше минимума — не увеличивается). Примеры: туннель 800×450 → 600×338 (0.75) → 480×270 (0.6; 0.45 упирается в минимум 480×270); LAN 936×800 → 702×600 (0.75) → 562×480 (0.6) → 480×360 (0.45).
- **Снижение** (2 «плохих» подряд, не чаще раза в 2.5 с), строго по порядку: 1) качество JPEG −5 (пол 40); 2) для «лёгкого» профиля (запрошено ≤30 FPS — все актуальные клиенты) FPS не трогается — снижается масштаб разрешения `1.0→0.75→0.6→0.45` (качество остаётся 40); 3) для LAN с запрошенным >30 FPS (старые клиенты) — эффективный FPS по лестнице 60→50→40→30, а когда FPS уже 30 — масштаб разрешения `1.0→0.75→0.6→0.45`. Когда всё на минимумах (30 FPS / q40 / масштаб 0.45), дальше ничего не меняется.
- **Восстановление** (4 «хороших» подряд, не менее 4 с непрерывно хорошего приёма и не чаще раза в 3 с с последнего изменения): сначала масштаб разрешения обратно к 1.0 (`0.45→0.6→0.75→1.0`); только когда масштаб = 1.0 — качество JPEG +3 (до запрошенного) и, для старых LAN-клиентов (>30 FPS), эффективный FPS на ступень вверх к запрошенному (для запрошенных ≤30 FPS FPS не меняется). Любой плохой или нейтральный отзыв сбрасывает серию «хорошо».
- **`status.stream`:** `fps` — эффективный целевой FPS (у актуальных 30-FPS-клиентов всегда 30), `quality` — эффективное качество, `width`/`height` — эффективные размеры с учётом масштаба разрешения, `requestedFps`/`requestedQuality`/`requestedWidth`/`requestedHeight` — запрошенные клиентом, `resolutionScale` — текущий масштаб (`1.0`/`0.75`/`0.6`/`0.45`).
- **Watchdog:** если поток активен, но кадров нет дольше 3 с, агент перезапускает захват (не чаще раза в 3 с). Если кадры не приходят на телефон, мобильный клиент сам повторяет `stream_start` (примерно через 4.5 с без кадров, не чаще раза в 4 с).

Flow control по подтверждениям (ack-window, только при `ackFlow: true`):

- **Зачем.** На медленном канале (Quick Tunnel) неограниченная отправка 30 кадров/с раздувает буферы relay/cloudflared: RTT вырастает до десятков секунд, доставка падает до 4–7 FPS. Окно кадров «в полёте» не даёт очереди расти.
- **Окно.** `window = clamp(ceil(effective_fps × clamp(rttMs, 20, 500) / 1000) + 2, 2, 24)`, где `rttMs` — последний RTT из `stream_feedback` (по умолчанию 250 мс). Верхняя граница RTT в формуле — 500 мс: при туннельном джиттере 300–500 мс старое окно 10–11 кадров ограничивало бы 30 fps (window/RTT ≈ 25–28 fps); теперь при RTT 250 мс — 10 кадров, при 350 мс — 13, при 500 мс — 17. Дополнительно: `rttMs > 600` → окно ≤ 4; `rttMs > 1500` → окно ≤ 2. Примеры: 30 FPS / RTT 250 мс → 10 кадров; RTT 350 мс → 13; RTT 500 мс → 17; RTT 800 мс → 4; RTT 43000 мс → 2.
- **Отправка.** Пока `frames_sent − frames_acked ≥ window`, агент не отправляет новый кадр — последний кадр перезаписывается, очередь не растёт.
- **Валидация ack.** `n` — целое, `0 ≤ n ≤ frames_sent`; иначе `stream_ack` игнорируется. Учитывается только рост `n` (кумулятивно). `stream_ack` не влияет на адаптацию качества/FPS/разрешения.
- **Пауза кадров.** Окно не выключается по «тишине» ack'ов: при сбое захвата или кратком обрыве туннеля телефон не может подтверждать кадры, и отключение окна в этот момент приводило бы к залпу кадров и росту RTT после восстановления. Если кадры не идут, мобильный watchdog через ~4.5 с присылает новый `stream_start` — счётчики и окно сбрасываются; старые клиенты без `ackFlow` работают без окна.

agent → mobile (бинарные кадры, plaintext header):

```json
{"t":"frame","seq":12,"ts":1735000000000,"w":960,"h":540,"q":58,"fps":14.0,
 "cursor":{"x":0.512,"y":0.301,"visible":true},
 "screen":{"width":1920,"height":1080}}
```

`w/h` — размеры JPEG; `cursor.x/y` — нормализованные координаты (0..1) в пределах основного экрана; `screen` — размеры основного экрана в пикселях. Далее идут байты JPEG. Поток идёт только при `remoteEnabled=true` и хотя бы одном активном запросе; при `phonesOnline=0` агент автоматически останавливает поток.

### 5.3 Ввод

mobile → agent, все с `t:"input"` и полем `kind`:

| `kind` | Поля | Смысл |
|---|---|---|
| `move_rel` | `dx`, `dy` | Относительное смещение курсора в долях ширины/высоты экрана (может быть < 0). |
| `move_abs` | `x`, `y` | Абсолютная позиция 0..1. |
| `button` | `button:"left"\|"right"\|"middle"`, `action:"click"\|"double"\|"down"\|"up"` | Кнопки мыши (`action` по умолчанию `"click"`). |
| `wheel` | `dx`, `dy` | Прокрутка в «щелчках» колеса; `dy>0` — вверх, `dx>0` — вправо. Дробные значения накапливаются агентом. |
| `key` | `name` | Нажатие клавиши/сочетания: `enter`, `esc`, `tab`, `backspace`, `delete`, `up`, `down`, `left`, `right`, `home`, `end`, `pgup`, `pgdn`, `space`, `f1`..`f12`, `win`, `win+d`, `win+e`, `win+r`, `win+l`, `win+tab`, `alt+tab`, `alt+f4`, `ctrl+c`, `ctrl+v`, `ctrl+x`, `ctrl+z`, `ctrl+y`, `ctrl+a`, `ctrl+s`, `ctrl+f`, `printscreen`, `capslock`. |
| `text` | `text` ≤ 4000 символов | Ввод Unicode-текста; `\n` трактуется как Enter. |

При `remoteEnabled=false` ввод игнорируется. Никаких подтверждений на каждый ввод не отправляется.

### 5.4 Файлы

mobile → agent:

- `files_list`: `{t, requestId, path?}`. Пустой `path` → рабочая папка AI (`workspace_dir`). Специальный `path:"roots"` → список корней.
- `files_preview`: `{t, requestId, path}`.
- `files_mkdir`: `{t, requestId, path, name}`.
- `files_create`: `{t, requestId, path, name, content?}`.
- `files_rename`: `{t, requestId, path, newName}`.
- `files_delete`: `{t, requestId, path}` — требует подтверждения (см. §5.6).
- `files_search`: `{t, requestId, root, query}`.
- `files_set_workspace`: `{t, requestId, path}` — сделать папку рабочей для AI.
- `files_reveal`: `{t, requestId, path}` — открыть в Проводнике.

agent → mobile:

- `files_list`: `{t, requestId, ok:true, path, parent:string|null, entries:[{name, path, type:"dir"|"file", size, modified:number|null, ext?}], roots:[{name, path}], truncated?:boolean}` или `{t, requestId, ok:false, error}`.
  - `roots` всегда содержит: диски (`C:\`, …), `Домашняя папка`, `Рабочая папка AI`.
  - Для `path:"roots"` или отсутствующего `path` агентом выбирается рабочая папка (для `"roots"` — домашняя папка пользователя); `parent` — родительский каталог или `null`.
- `files_preview`: `{t, requestId, ok:true, path, name, kind:"text"|"image"|"other", size, modified, mime, content?, dataUrl?, truncated?:boolean, message?}` либо `{ok:false, error}`. Текст до 200 КиБ (обрезается), изображения до 1.5 МиБ (`dataUrl`).
- `files_op`: `{t, requestId, op:"mkdir"|"create"|"rename"|"delete"|"set_workspace"|"reveal", ok:boolean, path?, error?, denied?:boolean}`.
- `files_search`: `{t, requestId, ok:boolean, root?, results:[{name, path, type, size, modified}], truncated?:boolean, error?}`.

Ошибки — человекочитаемые на русском в поле `error`.

### 5.5 Подтверждения

agent → mobile:

```json
{"t":"approval_request","id":"apr_<hex>","kind":"tool"|"file_delete",
 "title":"Удалить файл?","detail":"C:\\Users\\...\\old.txt","risk":"high",
 "tool":"delete_path","contextId":"<requestId для file_delete>",
 "expiresAt":1735000120000}
```

mobile → agent: `{"t":"approval_decision","id":"apr_…","approved":true|false}`.

Таймаут 120 с → отказ. Если `phonesOnline=0` или удалённый доступ выключен, ожидающие подтверждения немедленно отклоняются. `detail` — до 4000 символов, показывается пользователю (не секрет). Для `file_delete` ответ приходит также в `files_op` с `requestId=contextId`.

### 5.6 AI Assistant

mobile → agent:

- `ai_chat`: `{t, requestId, text}` (текст 1–8000 символов; обрезается по краям). Один активный запрос: при занятости — `ai_error`.
- `ai_cancel`: `{t, requestId?}`.
- `ai_clear`: `{t}` — очистить диалог.

agent → mobile:

- `chat_history`: `{t, messages:[ChatMessage]}`.
- `chat_message`: `{t, requestId?, message:ChatMessage}` — сохранённое сообщение (эхо пользователя, финальный ответ ассистента).
- `ai_status`: `{t, requestId, phase:"thinking"|"tool"|"approval"|"finalizing", label?}`.
- `ai_delta`: `{t, requestId, text}` — приращение текста текущего ответа (черновик).
- `ai_tool_start`: `{t, requestId, callId, tool, label, summary}` — началось действие инструмента (мобильный клиент очищает черновик).
- `ai_tool_end`: `{t, requestId, callId, tool, label, summary, status:"done"|"error"|"denied", detail?}`.
- `ai_screenshot`: `{t, requestId, callId?, mime:"image/jpeg", data:"<base64>", width, height}` — превью скриншота для чата.
- `ai_error`: `{t, requestId, code, message}` — фатальная ошибка запроса.
- `ai_done`: `{t, requestId, ok:boolean, cancelled?:boolean}` — запрос завершён (успех/ошибка/отмена).

`ChatMessage`:

```json
{"id":"m_<uuid>","role":"user"|"assistant","content":"...","ts":1735000000000,
 "tools":[{"callId":"...","tool":"powershell","label":"Команда PowerShell","summary":"npm run build","status":"done"}]}
```

- `tools` есть только у assistant (может отсутствовать/быть пустым).
- При фатальной ошибке/отмене финальное assistant-сообщение не создаётся; `ai_error`/`ai_done` завершают поток.
- После успешного завершения агент отправляет `chat_message` с финальным assistant-сообщением и `ai_done {ok:true}`.
- История хранится на агенте; при подключении телефона приходит `chat_history` (последние 100 сообщений).
- Если активный AI-провайдер не настроен (`configured=false`), `ai_chat` завершается `ai_error` с кодом `ai_not_configured` и понятным сообщением.

## 6. Локальная панель агента (только localhost)

Базовый URL: `http://127.0.0.1:<local_ui_port>` (по умолчанию 8790). Доступ по токену: `GET /?token=<local_admin_token>` (HTML), API — заголовок `X-Exity-Token: <local_admin_token>` или query `?token=`. Без токена — 401.

| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | `/` | — | HTML-панель (при неверном токене 401) |
| GET | `/api/state` | — | `{deviceId, deviceName, remoteEnabled, relay:{url, httpUrl, publicUrl, connected, lastError}, publicUrl, tunnel:{enabled, state, url, error}, phonesOnline, ai:{configured, model, provider, providerId, workspace, providers:[{id, name, baseUrl, model, hasKey, active, configured, local}]}, pairing:{active, expiresAt?, url?}, version}` |
| POST | `/api/pairing/start` | `{}` | `{ok:true, url, qrDataUrl, expiresAt, warning?, code?}` или `{ok:false, error}`; создаёт привязку на relay и QR для телефона |
| POST | `/api/settings` | `{deepseekApiKey?, deepseekModel?, workspaceDir?, remoteEnabled?}` | `{ok:true, ai?:{configured, model}, workspace?, apiKeyChanged?}`; пустой `deepseekApiKey` не затирает сохранённый. Легаси-поля `deepseekApiKey`/`deepseekModel` меняют **активного** провайдера |
| POST | `/api/remote/toggle` | `{enabled:boolean}` | `{ok:true, remoteEnabled}` |
| POST | `/api/phones/revoke` | `{}` | `{ok:true, revoked}` |
| GET | `/api/audit?limit=50` | — | `{ok:true, entries:[…]}` |
| GET | `/api/ai/providers` | — | `{ok:true, activeProviderId, providers:[{id, name, baseUrl, model, hasKey, active, configured, local}], ai:{configured, model, provider, providerId}}` |
| POST | `/api/ai/providers` | `{name?, baseUrl, model, apiKey?, activate?}` | `{ok:true, provider, activeProviderId, providers}`; ошибки `{ok:false, error}` (лимит 20 провайдеров, некорректный адрес/модель/ключ) |
| POST | `/api/ai/providers/update` | `{id, name?, baseUrl?, model?, apiKey?, clearApiKey?}` | `{ok:true, provider, activeProviderId, providers}` |
| POST | `/api/ai/providers/delete` | `{id}` | `{ok:true, deleted, activeProviderId, providers}`; последнего провайдера удалить нельзя |
| POST | `/api/ai/providers/activate` | `{id}` | `{ok:true, provider, activeProviderId, providers}` |
| POST | `/api/ai/providers/test` | `{id?}` или `{baseUrl?, apiKey?}` | `{ok:true, models:[…]}` или `{ok:false, error}`; проверка — `GET {base_url}/models` с таймаутом 10 с, ключ не логируется |

Кнопка подготовки привязки в локальной панели называется **«Подготовить привязку телефона по QR-коду»** (в старых версиях — «…iPhone по QR-коду»).

AI-провайдеры (блок локальной панели **«AI-провайдеры (нейросети)»**):

- Любой OpenAI-совместимый сервер (`POST {base_url}/chat/completions`): DeepSeek `https://api.deepseek.com`, OpenAI `https://api.openai.com/v1`, OpenRouter `https://openrouter.ai/api/v1`, Groq `https://api.groq.com/openai/v1`, Together `https://api.together.xyz/v1`, а также локальные Ollama `http://<ip>:11434/v1`, LM Studio `http://<ip>:1234/v1`, vLLM `http://<ip>:8000/v1`, LocalAI. Поля: Название, Адрес API (IP или URL; без схемы добавляется `http://`), Модель, API-ключ (для локальных серверов можно пусто). До 20 провайдеров; последнего удалить нельзя.
- Ключи хранятся **только на ПК** в `config.json` в зашифрованном Windows DPAPI виде (`api_key_dpapi`); в API `/api/state` и `/api/ai/providers` возвращается только `hasKey`, на телефон, в relay и логи ключ не попадает. Публичные хосты без ключа — `configured=false`; локальные/приватные адреса без ключа — `configured=true` (Ollama/LM Studio/vLLM); для них в настройках AI подставляется плейсхолдер `exity-local-no-key` (клиент требует непустой ключ, локальный сервер игнорирует `Authorization`).
- Старый ключ DeepSeek мигрирует автоматически в провайдера `deepseek` (активный). Поля `deepseek_*` в `config.json` остаются зеркалом активного провайдера (легаси-совместимость). События аудита: `ai_provider_added`, `ai_provider_updated`, `ai_provider_deleted`, `ai_provider_activated`, `ai_provider_tested`.
- На телефоне AI-вкладка автоматически использует активного провайдера; в `hello`/`status` (`ai.model`, `ai.provider`, `ai.providerId`) видно, какой провайдер и модель активны.

Поля публичного доступа:

- `publicUrl` — **эффективный** публичный адрес, который будет использован в QR: URL туннеля Cloudflare, если `tunnel.state == "running"`; иначе сохранённый `public_relay_url`, если он не указывает на localhost/127.0.0.1; если сохранённый адрес пуст или указывает на localhost — LAN-адрес этого ПК `http://<LAN-IP>:8787` (хост подменяется на `detect_lan_ip()`), чтобы QR никогда не вёл на localhost. Если LAN-IP определить нельзя, остаётся сохранённое значение (с предупреждением в `/api/pairing/start`). `relay.publicUrl` — сохранённое значение из конфигурации.
- `tunnel` — `{enabled:boolean, state:"disabled"|"starting"|"running"|"error"|"stopped", url:string|null, error:string|null}`. При `tunnel_enabled=false` — `{enabled:false, state:"disabled", url:null, error:null}`.
- `POST /api/pairing/start`: если туннель включён, но ещё не готов, агент ждёт URL до 45 с. Если URL не получен, QR строится по `public_relay_url` с той же подменой localhost → LAN-IP, а в ответ добавляется `warning` с причиной (например, «QR-код использует LAN-адрес этого компьютера — телефон сможет подключиться только в той же Wi-Fi сети»). В `url` возвращается эффективный адрес (туннель или LAN); фрагмент `#pair=…` содержит E2E-ключ и на сервер не отправляется.
- События `tunnel_started` / `tunnel_error` пишутся в `audit.jsonl` и видны в `/api/audit`.

## 7. Формат конфигурации агента

Файл `config.json` в каталоге данных (по умолчанию `%APPDATA%\ExityRemoteAI`; переопределяется `EXITY_AGENT_DATA_DIR` — служба `install-service.ps1` использует `.local-data\agent`):

```json
{
  "device_id": "uuid", "device_name": "DESKTOP-…", "device_token": "base64url",
  "e2e_key": "base64url(32 bytes)", "local_admin_token": "base64url",
  "relay_url": "ws://127.0.0.1:8787/ws", "relay_http_url": "http://127.0.0.1:8787",
  "public_relay_url": "http://192.168.0.119:8787", "local_ui_port": 8790,
  "remote_enabled": true,
  "ai_providers": [
    {"id": "deepseek", "name": "DeepSeek", "base_url": "https://api.deepseek.com",
     "model": "deepseek-chat", "api_key_dpapi": "base64|null"}
  ],
  "ai_active_provider_id": "deepseek",
  "deepseek_api_key_dpapi": "base64|null",
  "deepseek_base_url": "https://api.deepseek.com", "deepseek_model": "deepseek-chat",
  "workspace_dir": "C:\\Users\\<user>\\Documents\\Exity AI Projects",
  "tunnel_enabled": false, "cloudflared_path": ""
}
```

- `tunnel_enabled` (bool, по умолчанию `false`) — запускать ли Cloudflare Quick Tunnel (`cloudflared tunnel --url <relay_http_url> --no-autoupdate --protocol http2`) и использовать выданный `https://<random>.trycloudflare.com` как публичный адрес для QR. `cloudflared_path` (строка, по умолчанию пусто) — явный путь к `cloudflared.exe`; пустое значение означает автопоиск: `<root>/bin/cloudflared.exe` → PATH → `Program Files\cloudflared\cloudflared.exe`.
- `ai_providers` — список AI-провайдеров `{id, name, base_url, model, api_key_dpapi}` (до 20); `ai_active_provider_id` — `id` активного. Старые поля `deepseek_api_key_dpapi`/`deepseek_base_url`/`deepseek_model` остаются зеркалом активного провайдера; при первом запуске без `ai_providers` старый ключ DeepSeek автоматически становится провайдером `deepseek` (активный).
- Журнал cloudflared: `<data_dir>/logs/cloudflared.log`: у службы (`install-service.ps1`) каталог данных — `.local-data\agent`, поэтому журнал лежит в `.local-data\agent\logs\cloudflared.log`; при прямом запуске — `%APPDATA%\ExityRemoteAI\logs\cloudflared.log`.

Переменные окружения (приоритет над файлом): `EXITY_AGENT_DATA_DIR`, `EXITY_RELAY_WS_URL`, `EXITY_RELAY_HTTP_URL`, `EXITY_PUBLIC_RELAY_URL`, `EXITY_LOCAL_UI_PORT`, `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL`, `DEEPSEEK_MODEL` (три последние — временное env-переопределение **только для встроенного провайдера `deepseek`**; для остальных провайдеров ключ задаётся в панели), `EXITY_TUNNEL_ENABLED` (`1/true/yes/on` — включить, `0/false/no/off` — выключить), `EXITY_CLOUDFLARED_PATH`.

## 8. Формат relay-конфигурации

`EXITY_RELAY_DATA_DIR` (по умолчанию `./data`), `EXITY_RELAY_HOST` (`0.0.0.0`), `EXITY_RELAY_PORT` (`8787`), `EXITY_RELAY_STATIC_DIR` (сборка PWA; по умолчанию `apps/mobile/dist`), `EXITY_RELAY_DB_PATH` (по умолчанию `<data>/relay.db`).
