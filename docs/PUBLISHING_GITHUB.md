# Публикация EXITY REMOTE AI на GitHub

Пошаговая инструкция: от проверки рабочей копии до первого push, CI и релиза `v1.0.0`. Команды — для Windows PowerShell из корня репозитория. Рекомендуемое имя публичного репозитория — `exity-remote-ai` (лицензия MIT уже лежит в корне).

> **Главное правило:** в публичный репозиторий попадает вся история коммитов. Секреты, ключи, локальные данные и скриншоты реального рабочего стола не должны попасть туда **ни в одном коммите** — даже если вы «потом удалите файл».

## 1. Проверка чистоты репозитория

```powershell
git status                                    # нет ли неожиданных файлов в индексе/рабочей копии
git status --short --ignored | Select-Object -First 40   # что игнорируется
git check-ignore -v .local-data .venv bin bin\cloudflared.exe apps\mobile\node_modules apps\mobile\dist
```

Убедитесь, что:

- `.local-data/`, `.venv/`, `bin/` (в том числе `bin\cloudflared.exe`), `apps\mobile\node_modules/`, `apps\mobile\dist/`, `*.db`, `.env`, `config.json`, `pytest-of-*/` **не** попадают в git (команда `git check-ignore -v` должна показать правило из `.gitignore` для каждого пути);
- в репозиторий **попадают** `docs/screenshots/` (демонстрационные PNG), `apps/mobile/package-lock.json`, `tests/`, `.github/`, `deploy/`, `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`:

```powershell
git ls-files docs/screenshots apps/mobile/package-lock.json tests .github deploy | Select-Object -First 30
```

Проверка на секреты и личные данные в файлах, которые уходят в git (`--untracked` включает ещё не закоммиченные файлы; работает и до первого коммита):

```powershell
# ключи AI-провайдеров (sk-…) и похожие секреты
git grep --untracked -n -I -E "sk-[A-Za-z0-9_-]{20,}" -- . ":!docs/PUBLISHING_GITHUB.md"
# токены/ключи из локальной конфигурации (значения, а не имена полей)
git grep --untracked -n -I -E "(local_admin_token|device_token|e2e_key|phoneToken)\"?\s*[:=]\s*\"?[A-Za-z0-9_-]{20,}" -- . ":!docs/PUBLISHING_GITHUB.md"
# личные пути и старые адреса
git grep --untracked -n -I -E "C:\\\\Users\\\\[A-Za-z][A-Za-z0-9._-]+|C:/Users/[A-Za-z]|82\.24\.154\.122" -- . ":!docs/PUBLISHING_GITHUB.md"
# адреса туннелей не должны встречаться в документации/README (в коде и тестах это допустимо)
git grep --untracked -n -I -E "trycloudflare\.com" -- README.md docs deploy ":!docs/PUBLISHING_GITHUB.md"
```

Ожидаемые совпадения: `trycloudflare.com` в `apps/agent/exity_agent/tunnel.py` и тестах — это шаблон и тестовые адреса, а не рабочий туннель; синтетические длинные токены и пути `C:\Users\Owner` / `C:\Users\Mock` в тестах — допустимы. Всё остальное — повод остановиться и убрать файл/строку из истории до публикации. Отдельно проверьте скриншоты в `docs/screenshots/`: на них не должно быть пути вашего проекта, имени пользователя, реальных IP и адресов туннеля (в этом репозитории демонстрационные скриншоты стоит переснять с нейтральной рабочей папкой, если на них виден ваш путь).

Если репозиторий ещё не инициализирован:

```powershell
git init -b main
git add -A
git status --short          # глазами проверить список перед коммитом
git commit -m "Initial public release: EXITY Remote AI 1.0.0"
```

## 2. Автор коммитов (git identity)

```powershell
git config user.name  "Ваше Имя"
git config user.email "you@example.com"     # или username@users.noreply.github.com
git log -1 --format="%an <%ae>"
```

Хотите скрыть личную почту — включите в GitHub **Settings → Emails → Keep my email addresses private** и укажите в git адрес `username@users.noreply.github.com`.

## 3. Создание пустого репозитория на GitHub

1. Откройте [github.com/new](https://github.com/new).
2. **Repository name:** `exity-remote-ai`. **Description:** например «Remote control for a Windows PC from iPhone or Android + AI (DeepSeek/OpenAI-compatible) that runs tasks on the PC».
3. Выберите **Public** (или Private, если пока не готовы публиковать; CI и Security-функции доступны и там, но secret scanning/push protection для приватных — по тарифу).
4. **Не добавляйте** README, `.gitignore` и лицензию: они уже есть в репозитории, иначе истории разойдутся и первый push будет отклонён.
5. Нажмите **Create repository** и скопируйте адрес вида `https://github.com/<user>/exity-remote-ai.git`.

## 4. Первый push

```powershell
git branch -M main
git remote add origin https://github.com/<user>/exity-remote-ai.git
git remote -v
git push -u origin main
```

**Аутентификация.** При первом push Git for Windows откроет окно Git Credential Manager (вход через браузер или GitHub CLI). Токен сохранится в диспетчере учётных данных Windows, вводить его каждый раз не нужно. Если окно не появилось — установите/обновите Git for Windows или выполните `gh auth login` (см. ниже).

**Вариант с fine-grained PAT** (если браузерная аутентификация недоступна):

1. GitHub → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**.
2. Repository access: **Only select repositories** → `exity-remote-ai`. Permissions: **Contents → Read and write** (больше ничего не нужно). Короткий срок действия.
3. При запросе пароля вставьте токен **в поле пароля** (имя пользователя — ваш логин GitHub).
4. **Не** записывайте токен в URL remote (`https://<token>@github.com/...`) — он попадёт в `.git/config` и историю команд. Никогда не отправляйте токены и ключи в чат, issue, PR или переписку; при утечке сразу отзывайте.

**Альтернатива — GitHub CLI:**

```powershell
winget install --id GitHub.cli
gh auth login                 # GitHub.com → HTTPS → Login with a web browser
gh repo create exity-remote-ai --public --source . --remote origin --push `
  --description "Remote control for a Windows PC from iPhone or Android + AI (DeepSeek/OpenAI-compatible)"
```

`gh repo create` создаст репозиторий, добавит `origin` и отправит текущую ветку (убедитесь, что вы на `main`). Если репозиторий уже создан вручную, хватает `git push -u origin main`.

После push откройте страницу репозитория: README должен отобразиться с картинками, а на вкладке **Actions** — запуститься CI.

## 5. Настройки репозитория после push

- **Settings → General → Features:** включите **Issues** (шаблоны лежат в `.github/ISSUE_TEMPLATE/`); Discussions/Wiki — по желанию. Проверьте, что **Allow merge commits / squash** — как вам удобно.
- **Security:**
  - **Private vulnerability reporting** (Settings → Security → Reporting / Security → Advisories) — включите, чтобы работали GitHub Security Advisories из [SECURITY.md](../SECURITY.md);
  - **Dependabot alerts** и **Dependabot security updates** — включите (конфигурация обновлений — в `.github/dependabot.yml`);
  - **Secret scanning** и **Push protection** — включите, если доступны на вашем тарифе (для публичных репозиториев бесплатно). Push protection сразу блокирует push с ключом DeepSeek или токеном.
- **Actions:** вкладка **Actions** → убедитесь, что workflow **CI** выполняется. Jobs: `mobile` (Node 22: typecheck, test, build), `relay` (Python 3.12: pytest), `agent-unit` (Windows, Python 3.12: не-десктопные тесты агента, включая `test_tunnel.py`). Секреты для CI не нужны — workflow использует `permissions: contents: read` и не обращается к DeepSeek/Cloudflare. Если job упал, откройте лог шага.
- **Settings → Actions → General → Workflow permissions:** достаточно **Read repository contents** (workflow и так запрашивает только `contents: read`).
- **Ветка `main` (рекомендуется):** Settings → Branches → Add branch protection rule: требовать PR и успешные проверки `mobile`, `relay`, `agent-unit` перед merge. Для личного репозитория можно ограничиться обязательным CI.
- **Topics** (на главной странице репозитория): `windows`, `remote-desktop`, `iphone`, `android`, `pwa`, `deepseek`, `cloudflare-tunnel`, `fastapi`, `react`, `self-hosted`.

## 6. Релиз 1.0.0

```powershell
# после зелёного CI на main
git tag -a v1.0.0 -m "EXITY Remote AI 1.0.0"
git push origin v1.0.0
```

На GitHub: **Releases → Draft a new release** → выберите тег `v1.0.0` → заголовок «EXITY Remote AI 1.0.0» → опишите релиз (что вошло: Cloudflare Quick Tunnel без VPS, служба Windows, приватность, исправления; требования: Windows 10/11 x64, Python 3.11+, Node.js 20+ LTS, Git for Windows рекомендуется; известные ограничения — из README). Дайте ссылку на раздел README **«Как запустить на Windows (пошагово)»** — там пошаговая установка и ссылки на Python, Git Bash и Node.js. GitHub автоматически приложит **Source code (zip / tar.gz)** — этого достаточно; напомните скачать ZIP и **полностью распаковать** его перед запуском `.cmd`.

- **Не коммитьте** в репозиторий установочные `.exe`, `bin/cloudflared.exe`, архивы и сборки: бинарники — только вложением к Release. Когда появится готовый установщик (например, zip с `setup`-скриптами), приложите его к Release отдельно и укажите контрольную сумму (SHA-256) в описании.
- Для следующей версии: `git tag v1.0.1`, `git push origin v1.0.1`, новый Release. Тег можно создать и через веб-интерфейс **Releases → Choose a tag → Create new tag**.
- Проверьте, что README и `docs/PROTOCOL.md` соответствуют тегу (версия указана в конце README).

## 7. Как обновлять репозиторий потом

```powershell
git pull --rebase                # подтянуть изменения (если работали в другом месте)
# ... правки ...
git add -A
git status --short               # снова проверить: никаких .local-data, config.json, ключей, bin/, dist/
git commit -m "кратко: что и зачем"
git push
```

Для заметных изменений — ветка и Pull Request: `git switch -c feature/имя`, push ветки, PR, зелёный CI, merge. Перед каждым коммитом полезно помнить: `docs/screenshots/` — только демонстрационные изображения; логи, дампы, `audit.jsonl`, `chat.json` в git не кладём.

## 8. Что нельзя загружать на GitHub

- `.local-data/` (база relay, журналы, локальная конфигурация, скриншоты тестов) и `%APPDATA%\ExityRemoteAI\` (`config.json`, `audit.jsonl`, `chat.json`, `logs/`);
- ключи AI-провайдеров (`sk-…` и др.), токены, `e2e_key`, `pairSecret`, `local_admin_token`, содержимое QR-кодов;
- `bin/cloudflared.exe` и прочие бинарники, `apps/mobile/dist/`, `node_modules/`, `.venv/`;
- публичные адреса **вашего** туннеля (`https://<random>.trycloudflare.com`) — в документации и issue;
- скриншоты реального рабочего стола с личными данными, имена пользователей, пути вида `C:\Users\<реальное имя>`, IP-адреса ваших машин и серверов;
- `.env` с реальными значениями (шаблон `deploy/.env.example` — можно).

**Если секрет всё же попал в коммит:** сначала отзовите его (перевыпустите скомпрометированные API-ключи AI-провайдеров; отзовите телефоны в локальной панели; при необходимости удалите `%APPDATA%\ExityRemoteAI\config.json` и привяжите телефон заново), затем вычистите историю (`git filter-repo`, интерактивный rebase) и сделайте force-push **до** того, как репозиторий стал публичным/его кто-то склонировал. Если репозиторий уже публичный — после отзыва секрета обратитесь в поддержку GitHub для очистки кэша/форков; помните, что копии могли остаться у других.

## 9. Если первый коммит сделан с нейтральным автором

Например, репозиторий инициализировал скрипт/другой человек с автором вида «EXITY Remote AI <noreply@example.com>», а вы хотите, чтобы автором первого коммита были вы:

```powershell
git config user.name  "Ваше Имя"
git config user.email "you@example.com"
git commit --amend --reset-author --no-edit      # только для последнего (первого) коммита
git log -1 --format="%an <%ae> %s"                # проверить
```

Если коммитов уже несколько и нужно переписать автора у всех (пока репозиторий никому не отдан):

```powershell
git rebase -r --root --exec "git commit --amend --no-edit --reset-author"
```

- **Force-push** (`git push --force-with-lease origin main`) допустим только **до** публикации/совместной работы. Если репозиторий уже виден другим или кто-то его склонировал — не переписывайте историю: оставьте как есть или попросите соавторов пересинхронизироваться.
- Менять автора имеет смысл только у своих коммитов; чужие авторства не подменяйте.
- Если репозиторий ещё никуда не отправлялся, а переписывать историю не хочется — проще не трогать: авторство коммита не влияет на лицензию и работу кода.

## 10. Финальный чек-лист перед публикацией

- [ ] `git status` чистый или содержит только осознанные изменения; `.local-data/`, `.venv/`, `bin/`, `dist/`, `node_modules/`, `config.json`, `*.db`, `.env` игнорируются.
- [ ] В `git ls-files` и истории нет ключей AI-провайдеров, токенов, `config.json`, `audit.jsonl`, `chat.json`, личных путей, старых IP и адресов вашего туннеля.
- [ ] `docs/screenshots/`, `apps/mobile/package-lock.json`, `tests/` присутствуют в репозитории.
- [ ] `README.md` открывается, картинки на месте, ссылки не ведут в никуда; раздел «Как запустить на Windows (пошагово)» соответствует скриптам (`setup.cmd` → `install-service.cmd` → `open-panel.cmd`).
- [ ] CI зелёный: `mobile`, `relay`, `agent-unit`.
- [ ] Включены Private vulnerability reporting, Dependabot, (если доступно) secret scanning + push protection.
- [ ] Создан тег `v1.0.0` и Release с описанием и автоматическим Source code zip.
- [ ] Ключи AI-провайдеров и токены **не** публиковались в чатах/issue; при сомнении — перевыпущены.
