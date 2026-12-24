// Живой E2E: настоящий relay + настоящий AgentRuntime (реальный захват экрана,
// файлы, локальная панель) + PWA в headless Chrome с iPhone-вьюпортом.
// Запуск из корня репозитория: node tests/live/live_ui_e2e.mjs
import { createRequire } from 'node:module';
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import readline from 'node:readline';

const require = createRequire(import.meta.url);
let playwright;
const candidatePaths = [
  process.env.EXITY_PLAYWRIGHT_PATH,
  'playwright',
].filter(Boolean);
for (const candidate of candidatePaths) {
  try { playwright = require(candidate); break; } catch { /* try next */ }
}
if (!playwright) {
  console.error('Playwright не найден. Установите его (npm i -D playwright) или задайте EXITY_PLAYWRIGHT_PATH к каталогу пакета playwright.');
  process.exit(2);
}
const { chromium, devices } = playwright;

const ROOT = path.resolve(import.meta.dirname, '..', '..');
const PY = path.join(ROOT, '.venv', 'Scripts', 'python.exe');
const RUN = path.join(ROOT, '.local-data', 'live-ui');
const SHOTS = path.join(RUN, 'screenshots');
fs.rmSync(RUN, { recursive: true, force: true });
fs.mkdirSync(SHOTS, { recursive: true });
fs.mkdirSync(path.join(RUN, 'relay-data'), { recursive: true });
fs.mkdirSync(path.join(RUN, 'workspace'), { recursive: true });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.once('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const port = srv.address().port;
      srv.close(() => resolve(port));
    });
  });
}

function killTree(pid) {
  if (!pid) return;
  try { spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { stdio: 'ignore', windowsHide: true }); } catch { /* ignore */ }
}

async function waitHealth(base, timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const r = await fetch(`${base}/api/health`);
      if (r.ok) return await r.json();
    } catch { /* not ready */ }
    await sleep(250);
  }
  throw new Error('relay did not become healthy');
}

const results = { steps: [], consoleErrors: [], pageErrors: [], screenshots: [] };
function step(name, extra = {}) {
  results.steps.push({ name, ...extra });
  console.log('STEP', name, Object.keys(extra).length ? JSON.stringify(extra) : '');
}

const port = await freePort();
const base = `http://127.0.0.1:${port}`;
let relayProc, agentProc, browser;
const children = [];

try {
  // ---------- relay ----------
  const relayOut = fs.openSync(path.join(RUN, 'relay-data', 'relay.log'), 'a');
  relayProc = spawn(PY, ['-m', 'exity_relay'], {
    cwd: ROOT,
    env: {
      ...process.env,
      EXITY_RELAY_DATA_DIR: path.join(RUN, 'relay-data'),
      EXITY_RELAY_STATIC_DIR: path.join(ROOT, 'apps', 'mobile', 'dist'),
      EXITY_RELAY_HOST: '127.0.0.1',
      EXITY_RELAY_PORT: String(port),
    },
    stdio: ['ignore', relayOut, relayOut],
    windowsHide: true,
  });
  children.push(relayProc.pid);
  const health = await waitHealth(base);
  step('relay_health', { ok: health.ok, version: health.version });

  // ---------- agent harness ----------
  const agentErr = fs.openSync(path.join(RUN, 'agent.log'), 'a');
  agentProc = spawn(PY, [
    '-u', path.join(ROOT, 'tests', 'live', 'live_agent_harness.py'),
    '--data-dir', path.join(RUN, 'agent-data'),
    '--workspace', path.join(RUN, 'workspace'),
    '--relay-ws', `ws://127.0.0.1:${port}/ws`,
    '--relay-http', base,
    '--public-url', base,
  ], { cwd: ROOT, env: { ...process.env, PYTHONIOENCODING: 'utf-8' }, stdio: ['ignore', 'pipe', agentErr], windowsHide: true });
  children.push(agentProc.pid);
  const rl = readline.createInterface({ input: agentProc.stdout });
  const ready = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('agent harness did not report ready')), 20000);
    rl.on('line', (line) => {
      if (line.startsWith('EXITY_READY ')) {
        clearTimeout(timer);
        resolve(JSON.parse(line.slice('EXITY_READY '.length)));
      }
    });
    agentProc.once('exit', (code) => { clearTimeout(timer); reject(new Error(`agent harness exited ${code}`)); });
  });
  step('agent_ready', { port: ready.port });

  browser = await chromium.launch({ channel: 'chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  const desktopCtx = await browser.newContext({ viewport: { width: 1440, height: 1020 }, locale: 'ru-RU' });
  const panel = await desktopCtx.newPage();
  panel.on('pageerror', (e) => results.pageErrors.push(`panel: ${e.message}`));
  panel.on('console', (m) => { if (m.type() === 'error') results.consoleErrors.push(`panel: ${m.text()}`); });
  await panel.goto(ready.panelUrl, { waitUntil: 'domcontentloaded' });
  await panel.getByRole('button', { name: /Подготовить привязку телефона по QR-коду/ }).waitFor({ timeout: 10000 });
  await panel.waitForFunction(() => document.querySelector('#chip-relay .chip-value')?.textContent?.includes('на связи'), null, { timeout: 10000 });
  await panel.screenshot({ path: path.join(SHOTS, '01-panel-idle.png') });
  results.screenshots.push('01-panel-idle.png');
  step('panel_loaded');

  const [pairResp] = await Promise.all([
    panel.waitForResponse((r) => r.url().includes('/api/pairing/start') && r.request().method() === 'POST', { timeout: 15000 }),
    panel.getByRole('button', { name: /Подготовить привязку телефона по QR-коду/ }).click(),
  ]);
  const pairing = await pairResp.json();
  if (!pairing.ok || !pairing.url || !pairing.qrDataUrl) throw new Error('pairing/start failed: ' + JSON.stringify(pairing));
  await panel.waitForSelector('#pairing-result:not(.hidden)');
  await panel.waitForFunction(() => { const img = document.querySelector('#qr-image'); return img && img.complete && img.naturalWidth > 50; }, null, { timeout: 8000 });
  await sleep(400);
  await panel.screenshot({ path: path.join(SHOTS, '02-panel-qr.png') });
  results.screenshots.push('02-panel-qr.png');
  step('panel_qr_ready', { expiresAt: pairing.expiresAt, warning: pairing.warning || '' });

  // ---------- iPhone-like page opening the QR link ----------
  const phoneCtx = await browser.newContext({
    ...devices['iPhone 13'],
    locale: 'ru-RU',
    userAgent: devices['iPhone 13'].userAgent,
  });
  const phone = await phoneCtx.newPage();
  phone.on('pageerror', (e) => results.pageErrors.push(`phone: ${e.message}`));
  phone.on('console', (m) => { if (m.type() === 'error') results.consoleErrors.push(`phone: ${m.text()}`); });
  await phone.goto(pairing.url, { waitUntil: 'domcontentloaded' });
  await phone.waitForSelector('.tabbar', { timeout: 20000 });
  const creds = await phone.evaluate(() => {
    const raw = localStorage.getItem('exity.creds.v1');
    return raw ? JSON.parse(raw) : null;
  });
  if (!creds || !creds.e2eKey || !creds.phoneToken) throw new Error('pairing did not persist credentials');
  const hashCleared = await phone.evaluate(() => !location.hash.includes('pair='));
  if (!hashCleared) throw new Error('pairing hash was not removed from URL');
  step('phone_paired', { deviceIdPrefix: String(creds.deviceId).slice(0, 8), hashCleared });

  // wait for live desktop frame
  await phone.waitForFunction(() => {
    const img = document.querySelector('.screen-img');
    return img && img.naturalWidth > 100 && img.src.startsWith('blob:');
  }, null, { timeout: 15000 });
  await sleep(900);
  await phone.screenshot({ path: path.join(SHOTS, '03-phone-desktop.png') });
  results.screenshots.push('03-phone-desktop.png');
  const desktopInfo = await phone.evaluate(() => ({
    viewport: [window.innerWidth, window.innerHeight],
    img: (() => { const i = document.querySelector('.screen-img'); return i ? [i.naturalWidth, i.naturalHeight] : null; })(),
    bodyText: (document.querySelector('.desktop-tab')?.textContent || '').replace(/\s+/g, ' ').slice(0, 220),
    tabs: [...document.querySelectorAll('[role="tab"]')].map((t) => t.textContent?.trim()),
  }));
  if (!desktopInfo.img || desktopInfo.img[0] < 100) throw new Error('no live desktop frame');
  step('desktop_stream_live', desktopInfo);

  // ---------- AI tab ----------
  await phone.getByRole('tab', { name: 'AI Assistant' }).click();
  const input = phone.getByLabel('Сообщение для AI-ассистента');
  await input.waitFor({ timeout: 5000 });
  await input.fill('Создай файл приветствия');
  await phone.getByRole('button', { name: 'Отправить сообщение' }).click();
  await phone.getByText('Готово! Я создал файл hello-ai.txt', { exact: false }).waitFor({ timeout: 20000 });
  await phone.screenshot({ path: path.join(SHOTS, '04-phone-ai-file.png') });
  results.screenshots.push('04-phone-ai-file.png');
  const created = fs.existsSync(path.join(RUN, 'workspace', 'hello-ai.txt'));
  const createdText = created ? fs.readFileSync(path.join(RUN, 'workspace', 'hello-ai.txt'), 'utf8') : '';
  if (!created || !createdText.includes('Привет от EXITY AI')) throw new Error('AI write_file did not create file');
  step('ai_write_file_ok', { created });

  await input.fill('Удали old.txt');
  await phone.getByRole('button', { name: 'Отправить сообщение' }).click();
  const allowButton = phone.getByRole('button', { name: 'Разрешить' });
  await allowButton.waitFor({ timeout: 20000 });
  await phone.screenshot({ path: path.join(SHOTS, '05-phone-ai-approval.png') });
  results.screenshots.push('05-phone-ai-approval.png');
  const oldExistsBefore = fs.existsSync(path.join(RUN, 'workspace', 'old.txt'));
  if (!oldExistsBefore) throw new Error('old.txt was deleted before approval!');
  const approvalText = (await phone.locator('.approval-card, [role="dialog"]').first().textContent().catch(() => '') || '').replace(/\s+/g, ' ').slice(0, 300);
  step('approval_modal_shown', { oldExistsBefore, text: approvalText });
  await allowButton.click();
  await phone.getByText('Файл old.txt удалён с компьютера', { exact: false }).waitFor({ timeout: 25000 });
  const oldExistsAfter = fs.existsSync(path.join(RUN, 'workspace', 'old.txt'));
  if (oldExistsAfter) throw new Error('old.txt still exists after approval');
  await sleep(300);
  await phone.screenshot({ path: path.join(SHOTS, '06-phone-ai-done.png') });
  results.screenshots.push('06-phone-ai-done.png');
  const aiBody = (await phone.locator('.tab-panel').filter({ hasText: 'Файл old.txt удалён' }).first().textContent().catch(() => '') || '').replace(/\s+/g, ' ').slice(0, 260);
  step('ai_powershell_approved_and_done', { oldExistsAfter, text: aiBody });

  // ---------- Files tab ----------
  await phone.getByRole('tab', { name: 'Files' }).click();
  await phone.getByText('hello-ai.txt', { exact: true }).waitFor({ timeout: 10000 });
  await phone.getByText('проект', { exact: true }).waitFor({ timeout: 5000 });
  await sleep(300);
  await phone.screenshot({ path: path.join(SHOTS, '07-phone-files.png') });
  results.screenshots.push('07-phone-files.png');
  step('files_list_ok');
  await phone.getByText('hello-ai.txt', { exact: true }).click();
  await phone.getByText('Привет от EXITY AI', { exact: false }).waitFor({ timeout: 8000 });
  await sleep(250);
  await phone.screenshot({ path: path.join(SHOTS, '08-phone-file-preview.png') });
  results.screenshots.push('08-phone-file-preview.png');
  step('files_preview_ok');
  await phone.getByLabel('Закрыть предпросмотр').click();

  // ---------- kill switch via local panel ----------
  await phone.getByRole('tab', { name: 'Desktop' }).click();
  // ensure stream live first, then toggle off
  await panel.locator('#remote-toggle').click();
  await phone.locator('.screen-empty-title', { hasText: 'Удалённый доступ приостановлен на компьютере' }).waitFor({ timeout: 10000 });
  await sleep(400);
  await phone.screenshot({ path: path.join(SHOTS, '09-phone-remote-paused.png') });
  results.screenshots.push('09-phone-remote-paused.png');
  await panel.screenshot({ path: path.join(SHOTS, '10-panel-remote-off.png') });
  results.screenshots.push('10-panel-remote-off.png');
  step('remote_disabled_kill_switch');
  await panel.locator('#remote-toggle').click();
  await phone.waitForFunction(() => {
    const img = document.querySelector('.screen-img');
    return img && img.naturalWidth > 100 && img.src.startsWith('blob:');
  }, null, { timeout: 15000 });
  step('remote_enabled_stream_resumed');

  // ---------- local panel state / audit ----------
  await panel.waitForFunction(() => document.querySelector('#chip-phone .chip-value')?.textContent?.trim() !== 'нет', null, { timeout: 8000 });
  await panel.locator('#audit-refresh').click();
  await sleep(400);
  await panel.screenshot({ path: path.join(SHOTS, '11-panel-after.png') });
  results.screenshots.push('11-panel-after.png');
  const panelText = (await panel.locator('body').textContent() || '').replace(/\s+/g, ' ');
  step('panel_audit_visible', { hasAiTool: panelText.includes('Команда PowerShell'), hasApproval: panelText.includes('разрешено') });

  results.ok = results.pageErrors.length === 0;
  console.log('RESULT ' + JSON.stringify({ ok: results.ok, pageErrors: results.pageErrors, consoleErrors: results.consoleErrors.slice(0, 10) }));
  if (!results.ok) process.exitCode = 1;
} catch (err) {
  console.error('LIVE_E2E_FAILED:', err && err.stack ? err.stack : String(err));
  try {
    if (browser) {
      for (const ctx of browser.contexts()) {
        for (const p of ctx.pages()) {
          await p.screenshot({ path: path.join(SHOTS, `failure-${Date.now()}.png`) }).catch(() => {});
        }
      }
    }
  } catch { /* ignore */ }
  console.log('RESULT ' + JSON.stringify({ ok: false, error: String(err), pageErrors: results.pageErrors, consoleErrors: results.consoleErrors.slice(0, 10), steps: results.steps }));
  process.exitCode = 1;
} finally {
  try { if (browser) await browser.close(); } catch { /* ignore */ }
  for (const pid of children.reverse()) killTree(pid);
}
