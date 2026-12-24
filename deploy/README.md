# EXITY REMOTE AI — развёртывание relay (необязательно)

> **Для личного использования этот каталог обычно не нужен.** По умолчанию работает режим без VPS: Windows-агент сам запускает Cloudflare Quick Tunnel и получает HTTPS-адрес для iPhone, а relay поднимается локально на том же ПК — см. «Быстрый старт» в [README.md](../README.md). Материалы ниже пригодятся, если нужен постоянный домен, собственный relay в интернете или вы не хотите использовать Quick Tunnel.

Relay — «тупой» посредник между Windows-агентом и мобильным PWA:

- принимает исходящие WebSocket-подключения агента и телефонов на `/ws`;
- хранит устройства, сессии привязки и токены телефонов (в SQLite **только SHA-256 хэши**, без открытых токенов);
- пересылает зашифрованные E2E конверты (`data`) и бинарные кадры экрана (только `agent → mobile`);
- раздаёт собранное PWA (статика из `apps/mobile/dist`).

Relay **не видит** ключ E2E, экран, ввод, файлы, чат и ключ DeepSeek. Но транспорт всё равно важен:

> **HTTPS/WSS обязателен** для установки PWA на iPhone («На экран „Домой“») и для встроенного сканера QR-кода (доступ к камере
> браузер даёт только в защищённом контексте). В штатном режиме HTTPS даёт туннель Cloudflare Quick Tunnel (без VPS и аккаунта,
> см. README). По локальному **HTTP** приложение работает только как обычная вкладка Safari
> (QR можно отсканировать камерой iPhone и открыть ссылку в Safari) — этого достаточно для быстрой проверки в LAN; этот же
> режим используется как резервный, когда туннель выключен или недоступен.

Файлы каталога:

| Файл | Назначение |
|---|---|
| `relay.Dockerfile` | multi-stage сборка: `node:22-alpine` собирает `apps/mobile` → `python:3.12-slim` ставит `apps/relay` и раздаёт PWA с `/app/static` |
| `relay.Dockerfile.dockerignore` | ignore-лист для BuildKit (контекст = корень репозитория) |
| `docker-compose.yml` | сервисы `relay` (внутренний, без публикации портов) и `caddy` (80/443, автоматический HTTPS); тома `relay_data`, `caddy_data`, `caddy_config` |
| `Caddyfile` | reverse proxy для `{$EXITY_PUBLIC_DOMAIN}`; WebSocket проксируется автоматически |
| `.env.example` | шаблон `deploy/.env` с `EXITY_PUBLIC_DOMAIN` |

## Переменные окружения relay

| Переменная | По умолчанию | Смысл |
|---|---|---|
| `EXITY_RELAY_DATA_DIR` | `./data` | каталог данных (БД) |
| `EXITY_RELAY_HOST` | `0.0.0.0` | адрес прослушивания |
| `EXITY_RELAY_PORT` | `8787` | порт HTTP + WebSocket |
| `EXITY_RELAY_STATIC_DIR` | `<repo>/apps/mobile/dist` | собранное PWA; если каталога нет, `GET /` вернёт подсказку «not built» |
| `EXITY_RELAY_DB_PATH` | `<data>/relay.db` | файл SQLite |
| `EXITY_RELAY_LOG_LEVEL` | `INFO` | уровень логов приложения (необязательно) |

Во всех сценариях агент сам открывает **исходящее** WSS-соединение к relay; входящие порты на ПК открывать не нужно.

---

## Способ 1. Локально в LAN (Windows, HTTP) — резервный режим и разработка

Подходит для быстрой проверки и работы без интернета: ПК и iPhone в одной сети Wi-Fi. В этом режиме туннель Cloudflare не используется, а QR-код в панели агента ведёт на LAN-адрес `http://<ip-пк>:8787` (если туннель выключен или не запустился).

1. Зависимости уже в `.venv` (fastapi, uvicorn, websockets, httpx, pytest). Поставить сам relay (editable):

   ```powershell
   .venv\Scripts\python.exe -m pip install -e apps\relay --no-deps
   ```

2. Собрать PWA (нужен Node 20+):

   ```powershell
   cd apps\mobile
   npm ci        # или npm install, если нет package-lock.json
   npm run build
   cd ..\..
   ```

   Результат — `apps\mobile\dist`; relay подхватывает его автоматически (`EXITY_RELAY_STATIC_DIR` можно не задавать).

3. Запустить relay и агента (локальный режим):

   ```powershell
   .\scripts\start-local.ps1
   ```

   Скрипт сам определяет LAN-IP, запускает relay на `0.0.0.0:8787` в фоне, затем агента в текущем окне (локальная панель — `http://127.0.0.1:8790/?token=…`). Relay можно запустить и отдельно:

   ```powershell
   .\scripts\run-relay.ps1
   ```

   Проверка: `http://127.0.0.1:8787/api/health` → `{"ok":true,"service":"exity-relay","version":"1.0.0"}`. С `EXITY_RELAY_HOST=127.0.0.1` relay доступен только с этого ПК (так делают для Tailscale Serve, см. способ 3).

4. Брандмауэр Windows: разрешить входящий TCP 8787 только для частной сети (или разрешить в диалоге при первом запуске):

   ```powershell
   New-NetFirewallRule -DisplayName "EXITY relay 8787" -Direction Inbound -Protocol TCP -LocalPort 8787 -Action Allow -Profile Private
   ```

5. Агент, запущенный через `start-local.ps1`, уже настроен на локальный relay. Для автозапуска или отдельного запуска сохраните параметры один раз:

   ```powershell
   .\scripts\install-agent.ps1 -RelayWsUrl "ws://192.168.0.119:8787/ws" -PublicRelayUrl "http://192.168.0.119:8787"
   ```

6. Телефон: откройте локальную панель агента на ПК и нажмите **«Подготовить привязку телефона по QR-коду»**, затем отсканируйте QR камерой iPhone и откройте ссылку в Safari. Установка на экран «Домой» и встроенный сканер в HTTP-режиме недоступны — для них нужен HTTPS (способы 2 или 3).

> HTTP в LAN допустим только в доверенной сети: полезная нагрузка зашифрована E2E, но транспорт не защищён от перехвата/подмены. Для интернета — только HTTPS/WSS.

---

## Способ 2. VPS с Docker + Caddy (HTTPS; постоянный адрес, если Quick Tunnel не подходит)

Нужен VPS с публичным IP и домен, например `relay.example.com`.

1. DNS: A-запись (и AAAA, если есть IPv6) домена указывает на IP VPS.
2. Брандмауэр VPS: открыть входящие **TCP 80** и **TCP 443** (и **UDP 443**, если нужен HTTP/3). Порт 8787 наружу **не** открывать.
3. Установить Docker Engine и плагин `docker compose`.
4. В каталоге репозитория на VPS:

   ```bash
   cd deploy
   cp .env.example .env
   # в .env: EXITY_PUBLIC_DOMAIN=relay.example.com
   docker compose up -d --build
   curl https://relay.example.com/api/health
   ```

   Сборка занимает несколько минут (скачиваются node/python-образы и npm-пакеты). Caddy сам получает сертификат Let's Encrypt для `EXITY_PUBLIC_DOMAIN` (нужны доступные 80/443 и корректный DNS). Контекст сборки — корень репозитория; `deploy/relay.Dockerfile.dockerignore` (работает с BuildKit, включённым по умолчанию в актуальном Docker) исключает из него `.venv`, `node_modules`, `dist`, `data` и тесты, чтобы в образ не попали артефакты с Windows-хоста. Если сборка запускается с `DOCKER_BUILDKIT=0`, удалите `apps/mobile/node_modules` и `apps/mobile/dist` перед сборкой или включите BuildKit (`DOCKER_BUILDKIT=1`).

5. Как это устроено: `relay.Dockerfile` собирает `apps/mobile` (`npm ci && npm run build`, если есть `package-lock.json`, иначе `npm install && npm run build`), затем ставит `apps/relay` в `python:3.12-slim`, копирует `dist` в `/app/static`, создаёт непривилегированного пользователя `relay` и хранит БД в томе `relay_data` (`/data/relay.db`). Контейнер `relay` доступен только внутри compose-сети (`expose: 8787`), `caddy` слушает 80/443 и проксирует на `relay:8787` (WebSocket работает через Caddy без дополнительных настроек, лимит сообщения 4 МиБ задан в relay).
6. Настройки агента на ПК (сохраняются в `%APPDATA%\ExityRemoteAI\config.json`):

   ```powershell
   .\scripts\install-agent.ps1 -RelayWsUrl "wss://relay.example.com/ws" -PublicRelayUrl "https://relay.example.com" -StartNow
   ```

   Параметр `-StartNow` сразу запускает агента в фоне (иконка EXITY в трее). Без него агент запустится при следующем входе в Windows. Скрипт также создаёт в меню «Пуск» ярлык «EXITY Remote AI — Панель управления» и ярлык автозапуска в папке «Автозагрузка».
7. iPhone: открыть `https://relay.example.com/` в Safari → «Поделиться» → «На экран „Домой“». Встроенный сканер QR в установленном PWA работает (HTTPS). Привязка допускает несколько `claim` в течение TTL (по умолчанию 10 минут, 120–1800 с), поэтому один QR можно использовать и в Safari, и в установленном PWA.

Обслуживание:

```bash
cd deploy
docker compose logs -f relay caddy     # логи
docker compose ps                      # статусы/healthcheck
git pull && docker compose up -d --build   # обновление
docker compose down                    # остановить (тома сохраняются)
```

Том `caddy_data` хранит сертификаты и ACME-аккаунт — не удаляйте его без необходимости (частые перевыпуски упираются в лимиты Let's Encrypt).

---

## Способ 3. Tailscale Serve (HTTPS без VPS и без проброса портов)

ПК и iPhone в одном tailnet (оба с установленным Tailscale, вход в один аккаунт).

1. Запустить relay локально, привязав его к localhost (чтобы порт 8787 не был доступен из LAN):

   ```powershell
   .\scripts\start-local.ps1 -RelayOnly -RelayHost 127.0.0.1
   ```

   PWA должно быть собрано (см. способ 1).

2. Опубликовать relay в tailnet с автоматическим HTTPS-сертификатом:

   ```powershell
   tailscale serve --bg 8787
   tailscale serve status
   ```

   В новых версиях Tailscale адрес будет вида `https://<имя-пк>.<tailnet>.ts.net` (MagicDNS). В старых версиях эквивалент: `tailscale serve https / http://127.0.0.1:8787`. Если HTTPS в tailnet ещё не включён, включите его в админ-консоли Tailscale (DNS → HTTPS Certificates). Выключить публикацию: `tailscale serve reset` (или `tailscale serve --https=443 off`).

3. Настройки агента на ПК:

   ```powershell
   .\scripts\install-agent.ps1 -RelayWsUrl "wss://<имя-пк>.<tailnet>.ts.net/ws" -PublicRelayUrl "https://<имя-пк>.<tailnet>.ts.net" -StartNow
   ```

4. iPhone: приложение Tailscale установлено и подключено; открыть `https://<имя-пк>.<tailnet>.ts.net/` в Safari → «На экран „Домой“». HTTPS настоящий (сертификат Tailscale), поэтому установка PWA и камера для сканера QR работают. ПК должен быть включён, tailnet — активен.

---

## Порты

| Порт | Протокол | Где | Назначение |
|---|---|---|---|
| 8787 | TCP (HTTP + WS) | relay (локально / внутри контейнера) | API `/api/*`, WebSocket `/ws`, статика PWA |
| 80 | TCP | Caddy на VPS | ACME HTTP-01 и редирект на HTTPS |
| 443 | TCP + UDP | Caddy на VPS | HTTPS/WSS (UDP — опционально HTTP/3) |
| 8790 | TCP | только `127.0.0.1` на ПК | локальная панель агента (к relay не относится) |

Агент не открывает входящих портов. Relay в Docker не публикует 8787 на хост; в LAN-режиме 8787 слушается на `0.0.0.0` (или на `127.0.0.1` для Tailscale).

---

## Данные и резервная копия `relay.db`

В БД (`<EXITY_RELAY_DATA_DIR>/relay.db`, по умолчанию `./data/relay.db`; в Docker — том `relay_data`, файл `/data/relay.db`) хранятся только:

- `devices` — `deviceId`, имя, SHA-256 хэш `deviceToken`;
- `pairings` — `pairId`, SHA-256 хэш `proof`, срок `expiresAt`;
- `phones` — `phoneId`, SHA-256 хэши `phoneToken`.

Открытых токенов, ключей E2E, сообщений и файлов в БД нет. SQLite работает в режиме WAL (`relay.db-wal`, `relay.db-shm`), поэтому копировать файл «на горячую» без `sqlite3 backup` нельзя.

**Онлайн-бэкап (рекомендуется).** Локально (Windows), при работающем relay:

```powershell
.venv\Scripts\python.exe -c "import sqlite3; s=sqlite3.connect('data/relay.db'); d=sqlite3.connect('data/relay-backup.db'); s.backup(d); d.close(); s.close()"
```

В Docker:

```bash
cd deploy
docker compose exec relay python -c "import sqlite3; s=sqlite3.connect('/data/relay.db'); d=sqlite3.connect('/data/relay-backup.db'); s.backup(d); d.close(); s.close()"
docker compose cp relay:/data/relay-backup.db ./relay-backup.db
```

**Холодная копия.** Остановить relay (`docker compose stop relay` или Ctrl+C), затем скопировать `relay.db` (и, если они есть, `relay.db-wal` / `relay.db-shm`), после чего запустить снова.

**Восстановление.** Остановить relay, положить резервную копию как `relay.db` в каталог данных (в Docker — в том `relay_data`), удалить устаревшие `relay.db-wal` и `relay.db-shm`, запустить relay. Восстановленные устройства/телефоны продолжат работать со своими токенами; при необходимости отзовите телефоны (`DELETE /api/devices/{deviceId}/phones` или кнопка в локальной панели) и привяжите iPhone заново.

---

## Проверка и типичные проблемы

- `GET /api/health` → `{"ok":true,"service":"exity-relay","version":"1.0.0"}`.
- `GET /` отдаёт PWA; если сборки нет — страницу-подсказку «not built» (API при этом работает).
- **Caddy отдаёт 502** — контейнер `relay` не поднялся: `docker compose ps`, `docker compose logs relay`.
- **Сертификат не выдаётся** — проверьте DNS-запись и доступность TCP 80/443 с интернета, логи `docker compose logs caddy`.
- **На iPhone не устанавливается PWA / не открывается камера** — открыт HTTP-адрес; используйте способ 2 или 3 (HTTPS) либо Tailscale.
- **Установленное PWA «не видит» привязку из Safari** — на iOS у standalone-PWA отдельное хранилище; используйте встроенный сканер QR в самом PWA (нужен HTTPS) или отсканируйте QR камерой iPhone и откройте ссылку именно в Safari.
- **`/api/*` и `/ws`** никогда не перехватываются статикой; на неизвестные пути API relay отвечает `404 {"ok":false,"error":"not_found"}`.
