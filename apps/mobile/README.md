# EXITY Remote AI — мобильное PWA

Основные цели — **iPhone (Safari)** и **Android (Chrome)** + приложение с экрана «Домой»/«Установить приложение» (standalone). Тёмный интерфейс на русском, три вкладки: **Desktop**, **AI Assistant**, **Files**.

## Команды

```powershell
cd apps/mobile
npm install
npm run dev        # vite --host (LAN-разработка)
npm run typecheck  # tsc --noEmit
npm test           # vitest run (crypto/protocol/format)
npm run build      # tsc --noEmit && vite build → dist/
npm run preview    # предпросмотр собранного dist/
```

Сборка самодостаточна: relay раздаёт `apps/mobile/dist` (`EXITY_RELAY_STATIC_DIR`). Внешних CDN/шрифтов нет — Manrope и JetBrains Mono вшиты в бандл.

## Что внутри

```
index.html · public/                     PWA-оболочка (manifest, sw.js, иконки, favicon.svg)
src/lib/crypto.ts                        AES-256-GCM (WebCrypto + @noble/ciphers), SHA-256 (@noble/hashes),
                                         конверты JSON и бинарные кадры, pairing proof/QR-разбор
src/lib/connection.ts                    ExityClient: WS /ws, auth, presence, ping/pong (RTT), reconnect (0.8→10 c + jitter)
src/lib/pairing.ts                       POST /api/pairing/claim + русские ошибки
src/lib/storage.ts                       localStorage exity.creds.v1
src/lib/format.ts                        форматирование байт/дат/путей, хлебные крошки Windows-путей
src/state/ExityProvider.tsx              CoreContext (связь, статус, согласования) + AiContext (чат, live-активность)
src/state/streamStore.ts                 latest-frame-wins хранилище кадров (Blob URL, FPS, ревокация)
src/screens/PairingScreen.tsx            онбординг + автопривязка по #pair=…
src/screens/ScannerModal.tsx             встроенный QR-сканер (jsQR + getUserMedia)
src/tabs/DesktopTab.tsx                  stream_start/stop/feedback, режимы Тачпад/Экран/Просмотр
src/tabs/desktop/ScreenView.tsx          экран, зум/пан/щипок/двойное касание, прямой тач, курсор
src/tabs/desktop/Touchpad.tsx            тачпад: move_rel, клик, ПКМ, прокрутка, long-press drag
src/tabs/desktop/ControlDock.tsx         ЛКМ/ПКМ (hold-to-drag), виртуальная клавиатура (текст + спецклавиши)
src/tabs/AITab.tsx                       чат, стриминг, инструменты, скриншоты, ошибки, композер
src/tabs/FilesTab.tsx                    файловый менеджер, поиск, предпросмотр, создание/переименование/удаление
src/components/*                         Logo, Modal/Sheet, ApprovalModal, Toast, MarkdownView, Header
src/styles/*                             base, layout, pairing, desktop, ai, files
src/lib/__tests__/*                      vitest: NIST AES-GCM вектор, Python-интероп (JSON/кадры/proof), QR, протокол WS
scripts/gen_icons.py                     генерация PNG-иконок (чистый Python, без Pillow)
scripts/dev_mock_relay.py                dev-мок relay+агента (FastAPI+uvicorn) для сквозной проверки PWA
```

## Сквозное шифрование

- AES-256-GCM, nonce 12 байт, тег 16 байт в конце ciphertext.
- JSON: AAD `exity-remote-ai/json/v1/<deviceId>`; кадр: AAD `exity-remote-ai/frame/v1/<deviceId>`, `nonce || ciphertext+tag`, plaintext `uint32be(len) || headerJson || jpeg`.
- В HTTPS/`localhost` используется WebCrypto, на LAN-HTTP (где `crypto.subtle` недоступен) — `@noble/ciphers`; байты идентичны (проверено тестами и Python-векторами).
- `proof = base64url(SHA-256("exity-pair-v1:" + pairSecret))`; SHA-256 всегда через `@noble/hashes`.

## Локальная проверка без реального relay

```powershell
# из корня репозитория (нужен venv с fastapi, uvicorn, cryptography, Pillow)
.venv\Scripts\python.exe -u apps\mobile\scripts\dev_mock_relay.py --port 8765
# открыть в браузере (в мобильном размере) напечатанный URL http://127.0.0.1:8765/#pair=…
```

Мок раздаёт `dist/`, принимает claim, говорит по протоколу (hello/status/chat_history, кадры 960×540 с курсором, AI-стриминг с инструментом, согласованием и скриншотом, файлы, files_delete через approval). Только для разработки.

## Примечания

- `vite.config.ts`: `build.minify: 'terser'`, `build.target: 'esnext'` — обход блокировки временных файлов esbuild некоторыми антивирусами на Windows при `renderChunk`.
- Сборка `dist/index.html` подключает `/assets/*`; `public/sw.js` кеширует оболочку (network-first для навигации, cache-first для `/assets/*`), `/api/*` и `/ws` не кешируются.
- Камера и установка приложения (iPhone: «На экран „Домой“», Android: «Установить приложение») работают только по HTTPS (или `localhost`). В штатном режиме QR-код из локальной панели агента ведёт на HTTPS-адрес туннеля Cloudflare (`https://<random>.trycloudflare.com/#pair=…`), поэтому установка и встроенный сканер работают; если туннель недоступен, панель выдаёт LAN-адрес `http://<ip-пк>:8787/#pair=…` — тогда приложение открывается только как вкладка Safari.
- `npm run dev` (Vite) — только для разработки: service worker и камера требуют HTTPS или `localhost`, а привязка по QR в dev-режиме берётся с экрана PairingScreen или из мока. Для проверки «как на iPhone» собирайте `dist/` и открывайте его через relay (LAN или туннель).
