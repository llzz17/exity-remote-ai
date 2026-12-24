# Участие в разработке

Спасибо за интерес к EXITY REMOTE AI. Проект состоит из Windows-агента (Python), relay (FastAPI + SQLite) и мобильного PWA (React + Vite). Ниже — как поднять окружение, прогнать тесты и оформить изменение.

Установка для обычного пользователя (чистый Windows, ссылки на Python, Git Bash и Node.js) — в [README.md](README.md), раздел «Как запустить на Windows (пошагово)». Здесь — окружение разработчика.

## Требования

- Windows 10/11 — для агента и скриптов (`scripts/*.ps1`); relay и PWA можно разрабатывать на Linux/macOS.
- Python 3.11+ (проверено на 3.12), Node.js 20+ (CI использует Node 22), git.
- Для живого браузерного E2E — Chromium/Chrome (Playwright).

## Окружение разработчика

```powershell
# Из корня репозитория: .venv, зависимости relay + агента, сборка PWA
.\scripts\setup.cmd

# Запуск relay + агента (локальный LAN-режим, без установки службы)
.\scripts\start-local.ps1

# Локальная панель агента: http://127.0.0.1:8790/?token=… (открывает .\scripts\open-panel.cmd)
```

Постоянная служба (автозапуск relay, агента и туннеля): `.\scripts\install-service.cmd` (установит и сразу запустит) или `.\scripts\install-service.ps1 -Start`; состояние — `.\scripts\install-service.ps1 -Status`.

Ручной вариант: `.venv\Scripts\python.exe -m pip install -e "apps\relay[dev]" -e apps\agent`, затем `npm ci` в `apps/mobile`.

PWA можно разрабатывать без агента: `.venv\Scripts\python.exe -u apps\mobile\scripts\dev_mock_relay.py --port 8765` — мок relay+агента отдаёт протокол целиком.

## Тесты

Запускайте из корня репозитория после `setup`:

```powershell
.venv\Scripts\python.exe -m pytest apps\relay\tests -q            # relay: API, WebSocket, хранилище, статика
.venv\Scripts\python.exe -m pytest apps\agent\tests -q            # агент (часть тестов зависит от рабочего стола)
.venv\Scripts\python.exe -m pytest tests\test_e2e.py -q           # relay + агент + мобильный симулятор
cd apps\mobile; npm run typecheck; npm test; npm run build; cd ..\..
node tests\live\live_ui_e2e.mjs                                   # живой браузерный E2E (iPhone-вьюпорт)
```

- Тесты не должны обращаться к сети, реальному DeepSeek API и реальным данным пользователя: используйте скриптованные клиенты и временные каталоги (`tmp_path`).
- Тесты, которым нужен интерактивный рабочий стол (реальный захват экрана, `SendInput`, системные команды), в CI исключены: в `agent-unit` job запускается только не-десктопный набор. Новые тесты, не зависящие от рабочего стола, добавляйте в этот список (`.github/workflows/ci.yml`).
- Меняете протокол, формат сообщений или API — обновите [docs/PROTOCOL.md](docs/PROTOCOL.md) и тесты на обеих сторонах (Python ↔ TypeScript).
- Добавили тест — убедитесь, что он одинаково проходит на Windows (агент) и Linux (relay, PWA).
- Тесты, требующие прав администратора или меняющие профиль пользователя, не должны запускаться по умолчанию.

## Стиль кода

- **Python:** 3.11+, `from __future__ import annotations`, asyncio, аннотации типов, понятные сообщения об ошибках на русском (их видит пользователь). Новые зависимости — только после обсуждения в issue; агент должен работать на Windows 10/11, relay — на Linux.
- **TypeScript/React:** `npm run typecheck` без ошибок, функциональные компоненты и хуки, тексты интерфейса на русском, тёмная тема. Внешние CDN и шрифты не подключаем — сборка самодостаточна (шрифты вшиты в бандл).
- **Скрипты PowerShell:** `Set-StrictMode`/`$ErrorActionPreference = "Stop"`, понятные сообщения, идемпотентность, никаких секретов в командной строке и логах.
- **Документация:** русский язык, без неподтверждённых обещаний; скриншоты — только демонстрационные, без личных данных.

## Pull request

1. Ответвитесь от `main`, один PR — одна логичная задача.
2. Опишите: что изменено, зачем, как проверено (команды и результат), какие ограничения остались.
3. Обновите документацию и тесты вместе с кодом. Если меняется поведение протокола/API/UI — обновите [README.md](README.md) и [docs/PROTOCOL.md](docs/PROTOCOL.md).
4. Убедитесь, что CI зелёный (jobs `mobile`, `relay`, `agent-unit`).
5. Не смешивайте с изменением функциональность и массовый рефакторинг/переформатирование.
6. Коммиты — короткий императивный заголовок, в теле — «почему». Пример: `tunnel: fallback на LAN-адрес, если cloudflared не выдал URL`.

## Безопасность

- **Никогда не коммитьте** `.local-data/`, `config.json`, `bin/`, `dist/`, `node_modules/`, ключи DeepSeek, токены, `e2e_key`, `pairSecret`, публичные адреса туннеля своего ПК, скриншоты реального рабочего стола. Проверьте `git status` перед коммитом.
- Уязвимости — **не в публичные issue**, а приватно через GitHub Security Advisories: см. [SECURITY.md](SECURITY.md).
- Новые опасные возможности AI-инструментов должны проходить через политику (`policy.py`) и подтверждение на телефоне; доступ к служебному каталогу агента должен оставаться запрещённым.
