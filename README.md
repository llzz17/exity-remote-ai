# EXITY REMOTE AI

**Удалённое управление Windows-компьютером с iPhone + DeepSeek AI, который выполняет задачи прямо на компьютере.**

Windows-агент (Python) · Relay (FastAPI + SQLite) · Мобильное PWA (React + Vite, iPhone Safari / экран «Домой»). Экран, ввод, файлы и чат защищены сквозным шифрованием AES-256-GCM. Публичный HTTPS-доступ работает без VPS и без аккаунта — через Cloudflare Quick Tunnel, который запускает сам агент.

![Локальная панель агента с QR-кодом для iPhone](docs/screenshots/panel-qr.png)

| iPhone: подтверждение опасного действия | iPhone: файловый менеджер |
|---|---|
| ![Подтверждение](docs/screenshots/phone-approval.png) | ![Файлы](docs/screenshots/phone-files.png) |

Другие экраны: [ответ AI](docs/screenshots/phone-ai-done.png) · [предпросмотр файла](docs/screenshots/phone-file-preview.png) · [доступ приостановлен](docs/screenshots/phone-remote-paused.png) · [панель без QR](docs/screenshots/panel-idle.png).

## Что это

EXITY REMOTE AI — личный «пульт» для вашего ПК в кармане. На компьютере работает агент: он показывает рабочий стол, принимает касания и клавиатуру, открывает файлы и выполняет задачи DeepSeek. На iPhone открывается PWA с тремя вкладками — **Desktop**, **AI Assistant**, **Files**. Связь идёт через relay: он пересылает только зашифрованные конверты и хранит лишь SHA-256-хэши токенов.

Публичный доступ к компьютеру по умолчанию не требует VPS: агент сам поднимает Cloudflare Quick Tunnel и получает HTTPS-адрес вида `https://<random>.trycloudflare.com`. Телефон может быть в любой сети, а установка PWA на экран «Домой» и встроенный сканер QR работают, потому что адрес настоящий HTTPS. Каждый компьютер получает собственный адрес; центрального сервера и аккаунта Cloudflare нет. Альтернатива для тех, кому нужен свой домен, — самостоятельно развёрнутый relay (Docker + Caddy или Tailscale), см. [deploy/README.md](deploy/README.md).

## Возможности

| Раздел | Что умеет |
|---|---|
| **Desktop** | Трансляция основного экрана в реальном времени (JPEG-кадры по WebSocket; цель — до 30 FPS, в локальной сети измерено 30 FPS). Режим тачпада: ведение пальцем = курсор, тап = ЛКМ, два пальца = прокрутка, два пальца тапом = ПКМ, долгое нажатие + ведение = drag. Режим прямого касания «Экран», режим «Просмотр» с щипком и панорамой, виртуальные ЛКМ/ПКМ, экранная клавиатура iPhone с Unicode-вводом и спецклавишами, индикатор FPS/качества/задержки. |
| **AI Assistant** | Чат с DeepSeek (`deepseek-chat`, streaming, function calling), 12 инструментов: PowerShell, чтение/запись/редактирование/удаление файлов, листинг папок, поиск файлов, запуск программ (VS Code, браузер, Проводник, Блокнот, калькулятор, терминал), скриншот, GET-запрос к сайту, список и фокус окон. Опасные действия — только после подтверждения на телефоне; ход и результаты видны в чате. |
| **Files** | Диски, домашняя и рабочая папка, создание папок и файлов, переименование, предпросмотр текста и изображений, поиск, открытие в Проводнике, выбор рабочей папки AI. Удаление — только после подтверждения на телефоне. |
| **Привязка iPhone** | Кнопка **«Подготовить привязку iPhone по QR-коду»** в локальной панели на ПК: QR + инструкция для Safari и установки на экран «Домой». Встроенный сканер QR в самом PWA (нужен для standalone-режима: на iOS у установленного приложения отдельное хранилище). |
| **Публичный доступ без VPS** | Агент запускает `cloudflared.exe` (Cloudflare Quick Tunnel) и берёт выданный HTTPS-адрес для QR — телефон подключается из любой сети. В локальной панели видны публичный адрес этого компьютера и состояние туннеля. Если туннель выключен или недоступен, QR автоматически использует LAN-адрес `http://<ip-пк>:8787`. |
| **Служба Windows** | `install-service.ps1` регистрирует задачу планировщика `ExityRemoteAI`: supervisor `exity-service.ps1` в скрытом режиме поднимает relay и агент, перезапускает их при падении. Закрытие терминала не останавливает приложение; после перезагрузки всё стартует автоматически при входе в Windows. |
| **Безопасность** | Сквозное шифрование AES-256-GCM, на relay только SHA-256-хэши токенов, ключ DeepSeek только на ПК (Windows DPAPI), подтверждение опасных действий с телефона, kill switch (только за компьютером), журнал аудита, запрет доступа AI к служебной папке агента. |

## Как это работает

```
iPhone (Safari / PWA «Домой»)
   │  HTTPS / WSS:  https://<random>.trycloudflare.com/#pair=…
   ▼
Cloudflare Quick Tunnel  ← исходящее соединение cloudflared с ПК (без аккаунта и VPS)
   │  http://127.0.0.1:8787
   ▼
Relay (FastAPI + SQLite) на ПК  ◀── исходящий WSS ──  Windows Agent (Python 3.12)
   хранит только SHA-256 хэши токенов                    DXGI / mss · SendInput · файлы
   пересылает непрозрачные E2E-конверты                  DeepSeek API · политика · подтверждения · аудит
```

- **Туннель (режим по умолчанию, без VPS).** Агент запускает `bin\cloudflared.exe tunnel --url http://127.0.0.1:8787 --no-autoupdate --protocol http2 --edge-ip-version 4` (HTTP/2 и IPv4 — устойчивее на сетях с заблокированным QUIC или сломанным IPv6), читает из его вывода выданный адрес `https://<random>.trycloudflare.com` и использует его как публичный HTTPS-адрес для QR-привязки. Cloudflare не требует аккаунта; входящие порты на ПК и роутере не открываются. Туннель включается полем `tunnel_enabled` в `config.json` или `EXITY_TUNNEL_ENABLED=1`; путь к бинарнику — `cloudflared_path` / `EXITY_CLOUDFLARED_PATH` (по умолчанию ищется `bin\cloudflared.exe`, его скачивает `scripts\setup.ps1` → `scripts\download-cloudflared.ps1`). `install-service.ps1` включает туннель автоматически, если `cloudflared.exe` на месте; иначе остаётся LAN-режим. Журнал cloudflared — `<каталог данных агента>\logs\cloudflared.log`: у службы это `.local-data\agent\logs\cloudflared.log`, при прямом запуске — `%APPDATA%\ExityRemoteAI\logs\cloudflared.log`.
- **Relay.** Локальный relay на этом же ПК (`127.0.0.1:8787`): принимает исходящие WebSocket-подключения агента и телефона, регистрирует привязку, хранит токены только как SHA-256-хэши и раздаёт собранное PWA. Телефон попадает на него через туннель; при LAN-режиме — напрямую по адресу `http://<ip-пк>:8787`.
- **Самостоятельный relay (необязательно).** Тот же relay можно развернуть на VPS с доменом и Caddy (`deploy/docker-compose.yml`, автоматический HTTPS) или опубликовать через Tailscale Serve — тогда туннель не нужен, а в панели агента указываются `wss://`- и `https://`-адреса вашего relay. Инструкции: [deploy/README.md](deploy/README.md).
- **Привязка.** QR ведёт на `<публичный адрес>/#pair=<base64url(JSON{v,d,p,s,k,n})>`. Фрагмент `#pair=…` читается только на устройстве и на сервер не отправляется: в нём `deviceId`, `pairId`, `pairSecret`, `deviceName` и E2E-ключ `k`. Телефон отправляет на relay `{pairId, proof}` и получает `phoneToken`; ключ `k` остаётся на телефоне. QR действует 10 минут и допускает повторное получение токена (удобно для установки PWA).
- **Экран.** Поток включается только при открытой вкладке Desktop. Захват — DXGI Desktop Duplication (`dxcam` + OpenCV, до 60 fps захвата) с автоматическим откатом на `mss` + Pillow (~10–14 FPS). JPEG-кадры шифруются и идут бинарными сообщениями; качество адаптируется (35–72) по обратной связи от телефона.

Подробности: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · [docs/PROTOCOL.md](docs/PROTOCOL.md) (точный контракт сообщений).

## Быстрый старт (Windows 10/11)

Нужны: **Windows 10/11**, **Python 3.11+** (проверено на 3.12, 64-бит), **Node.js 20+**, доступ в интернет (туннель Cloudflare и DeepSeek), права администратора для установки службы.

```powershell
# 1. Зависимости: .venv, relay + агент, сборка PWA, cloudflared.exe в bin\ (2–5 минут)
.\scripts\setup.cmd

# 2. Служба: задача планировщика ExityRemoteAI (запуск при входе в Windows, с наивысшими правами)
#    PowerShell от имени администратора (скрипт сам запросит права через UAC):
.\scripts\install-service.ps1 -Start

# 3. Локальная панель агента в браузере (http://127.0.0.1:8790, токен подставляется сам)
.\scripts\open-panel.cmd
```

1. В локальной панели на компьютере нажмите **«Подготовить привязку iPhone по QR-коду»**. Если туннель запущен, QR ведёт на `https://<random>.trycloudflare.com/#pair=…`; если нет — на LAN-адрес `http://<ip-пк>:8787/#pair=…` (панель показывает, какой адрес используется).
2. На iPhone откройте **«Камеру»** и наведите на QR-код → нажмите на появившуюся ссылку. Откроется Safari, привязка произойдёт автоматически, появится вкладка **Desktop** с экраном компьютера.
3. Установите приложение: в Safari **«Поделиться» → «На экран „Домой“»**. Это работает по HTTPS-адресу туннеля.
4. Если приложение уже установлено на экран «Домой» (у него отдельное хранилище), откройте его и нажмите **«Сканировать QR-код»** — встроенная камера отсканирует тот же QR (кнопку в панели при необходимости нажмите ещё раз; QR действует 10 минут).

### Публичный адрес или локальная сеть?

- **Туннель активен** (в панели «туннель активен» и показан адрес `https://…trycloudflare.com`): QR использует HTTPS-адрес туннеля. Телефон может быть в любой сети — дома, в мобильном интернете, в гостях. Настоящий HTTPS даёт установку на экран «Домой» и работу встроенного сканера QR. Входящие порты на ПК не нужны.
- **Туннель выключен или не запустился** (нет интернета, `cloudflared.exe` не найден, Cloudflare недоступен): QR использует LAN-адрес `http://<ip-пк>:8787`. Приложение работает только в той же Wi-Fi-сети и только как вкладка Safari — без установки на экран «Домой» и без камеры (ограничение iOS для HTTP). Полезная нагрузка при этом всё равно зашифрована E2E.
- **LAN-адрес и брандмауэр.** Для LAN-режима разрешите входящий TCP 8787 только для частной сети (PowerShell от администратора, один раз):
  ```powershell
  New-NetFirewallRule -DisplayName "EXITY relay 8787" -Direction Inbound -Protocol TCP -LocalPort 8787 -Action Allow -Profile Private
  ```
- **Если в панели «Публичный доступ выключен»** (например, `cloudflared.exe` не был скачан при установке) — перезапустите установку службы: она докачает `cloudflared.exe` и включит туннель:
  ```powershell
  .\scripts\install-service.ps1 -Start
  ```
  Для прямого запуска без службы туннель включается так: `.venv\Scripts\python.exe -m exity_agent.configure --tunnel-enabled` (и `--data-dir <каталог>`, если конфиг лежит не в `%APPDATA%\ExityRemoteAI`).

> **Честно о Quick Tunnel.** Случайный адрес `https://<random>.trycloudflare.com` меняется после перезапуска агента или туннеля. Если после перезапуска ПК телефон пишет «нет связи», откройте панель и нажмите «Подготовить привязку iPhone по QR-коду» ещё раз — новый QR уже с новым адресом; отсканируйте его камерой iPhone или встроенным сканером. Снаружи домашней сети задержка зависит от ближайшего узла Cloudflare и может быть выше, чем в LAN. Туннель — сторонний сервис: без интернета он не работает, а доступность зависит от Cloudflare. Для полностью автономного варианта используйте LAN-режим или свой relay (VPS/Tailscale).

### Управление службой

```powershell
.\scripts\install-service.ps1 -Status      # состояние задачи ExityRemoteAI и запущенных процессов
.\scripts\install-service.ps1 -Start       # запустить сейчас (и перезапустить, если уже установлена)
.\scripts\install-service.ps1 -Uninstall   # удалить задачу и остановить процессы EXITY (данные в .local-data сохраняются)
.\scripts\open-panel.cmd                   # открыть локальную панель (токен подставляется автоматически)
```

- Служба — это задача планировщика Windows `ExityRemoteAI` (запуск при входе пользователя, с наивысшими правами). Её supervisor `scripts\exity-service.ps1` в скрытом режиме следит за relay и агентом: запускает, если они не работают, и перезапускает при завершении. Закрытие терминала, DSH или сессии ассистента не останавливает relay, агента и туннель.
- Служба хранит данные в `.local-data\` (конфиг и журналы агента — `.local-data\agent\`, база relay — `.local-data\relay\`, журналы supervisor/relay — `.local-data\logs\`, там же `service.log`). Этот каталог в `.gitignore` — не коммитьте его. Агент при этом запускается без иконки в трее; панель открывается через `open-panel.cmd`.
- **Права администратора не декоративны:** Windows UIPI не даёт процессу с обычными правами управлять мышью/клавиатурой, когда в фокусе окно, запущенное от администратора (например, Task Manager или консоль с правами администратора). Служба с наивысшими правами снимает это ограничение.
- **Пробный запуск без установки службы:** `.\scripts\start-local.ps1` поднимает relay и агента в текущем окне (останавливаются по Ctrl+C). Для автозапуска используйте `install-service.ps1`.
- Старый вариант автозапуска агента ярлыком в «Автозагрузке» (`scripts\install-agent.ps1`) сохранён для совместимости; для постоянной работы рекомендуется служба.

## DeepSeek AI

1. Получите API-ключ в кабинете DeepSeek: [platform.deepseek.com/api_keys](https://platform.deepseek.com/api_keys). Нужен положительный баланс — запросы идут с вашего ПК напрямую в DeepSeek.
2. Откройте локальную панель (`.\scripts\open-panel.cmd`) и в карточке **DeepSeek** вставьте ключ → «Сохранить настройки».
3. Ключ хранится **только на ПК**: в `config.json` в зашифрованном Windows DPAPI виде (в памяти процесса — в открытом виде). На телефон и relay он не передаётся; запросы к DeepSeek уходят с компьютера.
4. Для опытных пользователей: переменная окружения `DEEPSEEK_API_KEY` имеет приоритет над сохранённым ключом; модель — `deepseek-chat`.

**Не отправляйте ключ в чат, issue, pull request или переписку.** Для отзыва ключа удалите его в кабинете DeepSeek и сохраните новый в панели.

**Как AI работает с ПК:**

- DeepSeek получает системный промпт (правила, рабочая папка, дата) и 12 инструментов; модель сама выбирает инструмент, цикл продолжается до финального ответа (до 12 раундов), затем диалог и действия целиком видны в чате.
- Каждый вызов проходит через политику безопасности (`policy.py`):
  - **сразу** — чтение файлов, листинг/поиск, разрешённые dev-команды (git status/diff/log/add/commit, npm install/run/test/create, сборка и тесты), запуск приложений, скриншот, GET-запрос к сайту;
  - **подтверждение на телефоне** — удаление, запись/редактирование вне рабочей папки, разрушительные и системные команды PowerShell (Remove-Item, del, format, shutdown, Stop-Process, reg, Set-ItemProperty, Set-ExecutionPolicy, Invoke-WebRequest, iex, Start-Process, Set-Content/Out-File, `>`, `python -c`, `node -e`, `npx`, `pip install`, git push/reset/clean, winget install и т. п.);
  - **запрещено всегда** — доступ к каталогу данных агента (`%APPDATA%\ExityRemoteAI`, у службы — `.local-data\agent`), токенам, конфигу, E2E-ключу, локальной панели, попытки остановить агента, доступ к приватным IP через `fetch_url`.
- Подтверждение приходит на телефон модальным окном с таймером 2 минуты, риском и точным описанием действия. Если телефон не в сети, доступ выключен или время вышло — отказ. «Запомнить разрешение» нет. Если во время AI-задачи телефон отключается, задача отменяется, а ожидающие подтверждения отклоняются.
- Все вызовы инструментов, решения владельца, удаления файлов, настройки и привязки пишутся в `audit.jsonl` и видны в локальной панели. Скрытых действий нет.

## Безопасность

- **Сквозное шифрование:** AES-256-GCM (ключ 32 байта генерирует агент); ключ передаётся только в QR (`#pair=…`, фрагмент не уходит на сервер). AAD привязан к `deviceId` и типу (JSON/кадр), nonce случайный. Relay и Cloudflare не видят содержимое.
- **Relay хранит только хэши:** `deviceToken`, `phoneToken`, `proof` — как SHA-256; WebSocket-аутентификация первым сообщением (не в URL и не в логах).
- **Опасные действия — только с подтверждения телефона** (таймаут 120 с → отказ; без подключённого телефона — автоматический отказ). Удаление файлов — так же.
- **Kill switch:** переключатель «Удалённый доступ» в локальной панели/трее. При выключении агент останавливает поток, игнорирует ввод, файлы и AI, отклоняет подтверждения и отменяет активную AI-задачу. Включить можно только за компьютером.
- **Локальная панель** слушает только `127.0.0.1`, доступ по случайному токену, строгий CSP, без CORS; привязка и настройки — только из неё.
- **Секреты:** ключ DeepSeek — DPAPI или переменная окружения; не пишется в логи/аудит/чат. Каталог данных агента (`%APPDATA%\ExityRemoteAI`, у службы — `.local-data\agent`: `config.json`, `audit.jsonl`, `chat.json`, `logs/`) недоступен через файловый менеджер и AI.
- **Без входящих портов:** в режиме туннеля ПК не принимает входящих подключений из интернета; cloudflared и агент открывают только исходящие. Публичный адрес туннеля сам по себе не даёт доступа: API требует токены, привязка — одноразовый `proof`.
- **Служба работает с наивысшими правами** — это требование Windows UIPI для управления окнами, запущенными от администратора. Учитывайте это: любой код, получивший доступ к сессии службы, получает и её права.

Полная политика и правила сообщения об уязвимостях: [SECURITY.md](SECURITY.md).

## Проверка

Команды из корня репозитория (после `setup`):

```powershell
.venv\Scripts\python.exe -m pytest apps\relay\tests -q      # API, WebSocket, хранилище, статика relay
.venv\Scripts\python.exe -m pytest apps\agent\tests -q      # агент (часть тестов зависит от рабочего стола)
.venv\Scripts\python.exe -m pytest tests\test_e2e.py -q     # relay + агент + мобильный симулятор
cd apps\mobile; npm run typecheck; npm test; npm run build; cd ..\..
node tests\live\live_ui_e2e.mjs                             # живой браузерный E2E (headless Chrome, iPhone-вьюпорт)
```

Фактические результаты проверки **до добавления туннеля Cloudflare и сервисных скриптов** (Windows 11, 24.12.2026):

| Проверка | Результат |
|---|---|
| `apps/relay/tests` | **116 passed** |
| `apps/agent/tests` | **867 passed, 2 skipped** (пропущены: реальное перемещение курсора — рабочий стол сессии запрещает программный ввод; создание symlink без прав; включает тесты туннеля `test_tunnel.py`) |
| `tests/test_e2e.py` | **1 passed** — реальный relay (uvicorn) + реальный `AgentRuntime` + симулятор телефона: привязка по QR, E2E-кадр, файлы, AI-цикл, подтверждение `Remove-Item` и реальное удаление файла через PowerShell |
| `apps/mobile`: typecheck / test / build | **0 ошибок / 51 passed / собрано** |
| `tests/live/live_ui_e2e.mjs` | **ok: true, 0 pageerrors, 0 console errors**: панель → QR → привязка → живой поток → AI создал файл → подтверждение опасной команды → удаление → Files → kill switch → аудит |
| Замер в iPhone-вьюпорте по LAN (DXGI + OpenCV) | **30 FPS, RTT 4 мс, 936×526**; резервный захват `mss` + Pillow — ~10–14 FPS |

- **Реальный iPhone в тестах не использовался** (в среде разработки нет устройства). iOS-специфика проверена по коду и в Chromium с iPhone-вьюпортом и тач-эмуляцией: meta-теги, safe-area, `100dvh`, `visualViewport`, скрытое поле ввода, `touch-action`, standalone-сценарий со встроенным сканером. На реальном iPhone стоит вручную проверить: камеру в standalone-режиме, экранную клавиатуру/`visualViewport`, мультитач (щипок, два пальца, долгое нажатие) и установку на экран «Домой».
- **Туннель и сервисные скрипты** покрыты тестами `apps/agent/tests/test_tunnel.py` (без реального cloudflared и без сети) и проверяются в CI; живую проверку публичного адреса и автозапуска выполняйте на своём ПК (см. «Быстрый старт»).
- **CI** (`.github/workflows/ci.yml`, при push/PR): `mobile` — Node 22, `npm ci`, typecheck, test, build; `relay` — Python 3.12, `pytest apps/relay/tests`; `agent-unit` — Windows, Python 3.12, только не-десктопные тесты агента (в том числе туннель, политика, DeepSeek, инструменты, оркестратор, runtime, локальная панель, файлы). Тесты, требующие интерактивного рабочего стола, в CI исключены: на хостед-раннерах его нет.

## Ограничения

- **Только основной монитор**; многомониторность и передача звука не реализованы.
- **Видео — JPEG-кадры по WebSocket, не WebRTC:** проще сеть и меньше задержка, но выше трафик; качество адаптируется (35–72), целевой FPS — 30 в LAN (1–30). На слабом Wi-Fi или перегруженном телефоне FPS ниже.
- **У DeepSeek нет vision в этой интеграции:** инструмент `screenshot` сохраняет снимок и показывает его пользователю в чате, модель получает только метаданные.
- **Cloudflare Quick Tunnel:** задержка снаружи зависит от узла Cloudflare (может быть медленнее LAN), случайный адрес меняется после перезапуска (нужен новый QR), требуется интернет, сервис сторонний.
- **LAN HTTP на iOS:** без HTTPS нет установки на экран «Домой» и камеры для встроенного сканера — только вкладка Safari. Это ограничение iOS, а не приложения.
- **Автозапуск:** без `install-service.ps1` (или `install-agent.ps1`) служба не запускается сама; пробный `start-local.ps1` работает только пока открыто его окно. Задача планировщика стартует при входе пользователя в Windows.
- **Права администратора и UIPI:** с окнами, запущенными от администратора, ввод работает только у агента с повышенными правами (служба их даёт; `start-local.ps1` из обычной консоли — нет).
- **Docker-образ relay не собирался в среде разработки** (Docker не запускался); файлы `deploy/` проверены синтаксически и по структуре compose. HTTPS-развёртывание на VPS/Tailscale требует вашего домена/VPN.
- **Проверено на Windows 11 + Python 3.12 + Node 22**; другие версии Windows/Python/Node допустимы по требованиям, но не тестировались.

## Скрипты

| Файл | Назначение |
|---|---|
| `scripts/setup.ps1` / `setup.cmd` | Создаёт `.venv`, ставит relay и агента, собирает PWA, скачивает `cloudflared.exe` в `bin\` (через `download-cloudflared.ps1`). Параметры: `-SkipMobile`, `-PipIndexUrl <URL>`. |
| `scripts/download-cloudflared.ps1` | Скачивает `cloudflared.exe` из GitHub Releases в `bin\` (`-Force` — перекачать). Вызывается из `setup.ps1` и `install-service.ps1`. |
| `scripts/install-service.ps1` / `install-service.cmd` | Устанавливает службу (задача `ExityRemoteAI`); если прав администратора нет, сам запрашивает UAC. Включает туннель, если найден `bin\cloudflared.exe` (иначе LAN-режим). Параметры: `-Start`, `-Status`, `-Uninstall`, `-TaskName`, `-PauseAtEnd`. |
| `scripts/exity-service.ps1` | Скрытый supervisor службы: запускает relay и агента, перезапускает при завершении. Запускается планировщиком, вручную не нужен. |
| `scripts/open-panel.ps1` / `open-panel.cmd` | Открыть локальную панель запущенного агента (сам находит токен и порт). |
| `scripts/start-local.ps1` / `start-local.cmd` | Пробный запуск relay + агента в текущем окне. Параметры: `-RelayPort`, `-PanelPort`, `-RelayHost`, `-PublicRelayUrl`, `-RelayDataDir`, `-NoTray`, `-NoBrowser`, `-RelayOnly`. |
| `scripts/run-relay.ps1` | Запуск только relay в текущем окне (`-BindHost 127.0.0.1` — для Tailscale Serve). |
| `scripts/install-agent.ps1` / `.cmd` | Прежний автозапуск агента ярлыком в «Автозагрузке» + ярлык панели в меню «Пуск»; сохранение параметров relay (`-RelayWsUrl`, `-RelayHttpUrl`, `-PublicRelayUrl`, `-StartNow`, `-Uninstall`). |
| `python -m exity_agent.configure` | Сохранить настройки в `config.json`: `--relay-ws`, `--public-url`, `--tunnel-enabled` / `--tunnel-disabled`, `--cloudflared-path`. |
| `apps/mobile/scripts/gen_icons.py` | Перегенерация PNG-иконок PWA (stdlib). |
| `apps/mobile/scripts/dev_mock_relay.py` | Мок relay + агента для разработки PWA без ПК-агента. |

Агент запускается и напрямую: `.venv\Scripts\python.exe -m exity_agent` (флаги `--no-tray`, `--version`). Relay: `.venv\Scripts\python.exe -m exity_relay`.

## Структура проекта

```
apps/
  agent/exity_agent/
    config.py           конфиг, DPAPI-шифрование ключа DeepSeek, LAN-IP, tunnel_enabled/cloudflared_path
    crypto.py           AES-256-GCM, JSON/бинарные конверты, pairing proof/URL
    tunnel.py           Cloudflare Quick Tunnel: поиск cloudflared, запуск, URL, перезапуск
    relay_client.py     исходящий WebSocket + HTTP API relay (регистрация, привязка, отзыв)
    runtime.py          диспетчер: экран, ввод, файлы, AI, подтверждения, аудит, локальные API, туннель
    capture.py          захват экрана: DXGI (dxcam + OpenCV) → резерв mss + Pillow, JPEG, курсор
    input_controller.py SendInput: мышь, колесо, Unicode-текст, сочетания клавиш
    files.py            файловый менеджер, защита путей и служебной папки
    system_tools.py     PowerShell, запуск программ, SSRF-безопасный fetch_url, окна, скриншоты
    policy.py           трёхуровневая классификация действий AI
    deepseek.py         потоковый клиент DeepSeek (SSE, tool calls, отмена, ошибки)
    tool_executor.py    12 инструментов AI + запросы подтверждений
    orchestrator.py     цикл DeepSeek ↔ инструменты, события чата, история
    approval.py         менеджер подтверждений (таймаут, отмена при отключении телефона)
    local_ui.py + local_assets/  локальная панель (QR, публичный адрес, туннель, DeepSeek, аудит)
    tray.py, main.py    трей Windows, жизненный цикл, логирование
  relay/exity_relay/    FastAPI: API, WebSocket-хаб, SQLite, статика PWA
  mobile/               PWA: React 19, TypeScript, Vite; pairing/QR-сканер, Desktop, AI, Files
deploy/                 relay.Dockerfile, docker-compose.yml, Caddyfile, README (свой relay: VPS/Tailscale)
scripts/                setup / download-cloudflared / install-service / exity-service / open-panel / start-local / run-relay / install-agent
docs/                   архитектура, протокол, руководство по публикации, скриншоты
tests/                  сквозной тест (pytest) и живой браузерный E2E (Playwright)
```

Документация: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (архитектура) · [docs/PROTOCOL.md](docs/PROTOCOL.md) (протокол) · [deploy/README.md](deploy/README.md) (свой relay) · [docs/PUBLISHING_GITHUB.md](docs/PUBLISHING_GITHUB.md) (публикация на GitHub) · [CONTRIBUTING.md](CONTRIBUTING.md) (разработка и тесты) · [SECURITY.md](SECURITY.md) (безопасность) · [LICENSE](LICENSE) (MIT).

## Если что-то не работает

- **iPhone пишет «нет связи», хотя ПК включён.** Адрес Quick Tunnel сменился после перезапуска — откройте панель и подготовьте новый QR, отсканируйте его. В панели должно быть «туннель активен» и адрес `https://….trycloudflare.com`.
- **В панели «Публичный доступ выключен» или «туннель не запустился».** Перезапустите `.\scripts\install-service.ps1 -Start` (он докачает `cloudflared.exe` и включит туннель); проверьте интернет и журнал `.local-data\agent\logs\cloudflared.log` (при прямом запуске — `%APPDATA%\ExityRemoteAI\logs\cloudflared.log`). Пока туннеля нет, QR использует LAN-адрес.
- **iPhone не открывает LAN-адрес `http://<ip-пк>:8787`.** Разрешите TCP 8787 в брандмауэре Windows для частной сети (команда выше), убедитесь, что телефон в той же Wi-Fi-сети, а в QR — LAN-IP ПК, а не `127.0.0.1`.
- **Не сканируется QR / нет камеры в установленном PWA.** Нужен HTTPS-адрес (туннель Cloudflare, свой relay с Caddy или Tailscale Serve).
- **DeepSeek не настроен или «неверный ключ».** Сохраните ключ в карточке DeepSeek локальной панели, проверьте баланс на platform.deepseek.com. Ключ не попадёт в чат и логи.
- **Служба не отвечает или панель не открывается.** `.\scripts\install-service.ps1 -Status`; проверьте `http://127.0.0.1:8787/api/health` и журналы `.local-data\logs\service.log`, `.local-data\logs\relay.err.log`, `.local-data\agent\logs\agent.log` (при прямом запуске агент и relay пишут в `%APPDATA%\ExityRemoteAI\logs\` и `.local-data\relay\`). Токен панели — в `config.json` агента (`.local-data\agent\config.json` у службы); `open-panel.cmd` подставит его сам.
- **Агент не подключается после пересоздания базы relay.** Удалите `config.json` агента (`.local-data\agent\config.json` у службы или `%APPDATA%\ExityRemoteAI\config.json` при прямом запуске; либо смените `EXITY_AGENT_DATA_DIR`) и привяжите iPhone заново; либо не удаляйте `.local-data\relay` / том `relay_data`.
- **Забыт токен локальной панели.** Откройте её через `.\scripts\open-panel.cmd` (он сам находит конфиг агента и подставляет токен); из трея или ярлыка «EXITY Remote AI — Панель управления» в меню «Пуск» — если они созданы `install-agent.ps1`.

---

EXITY REMOTE AI · версия 1.0.0 · Python 3.12 · React 19 · FastAPI · DeepSeek · MIT
