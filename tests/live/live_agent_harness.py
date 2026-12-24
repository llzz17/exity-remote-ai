"""Live-агент для ручной/автоматической проверки PWA в реальном браузере.

Запускает настоящий AgentRuntime (реальный захват экрана, файловый менеджер,
инструменты, локальная панель с QR) и настоящий relay-клиент. DeepSeek
заменён скриптованным клиентом, чтобы проверять UI и подтверждения без
расхода API. Выводит одну строку `EXITY_READY {json}` и работает до сигнала.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "apps" / "agent") not in sys.path:
    sys.path.insert(0, str(ROOT / "apps" / "agent"))

from exity_agent.config import load_config  # noqa: E402
from exity_agent.deepseek import DeepSeekCancelled, LLMResponse, ToolCall  # noqa: E402
from exity_agent.local_ui import LocalPanelServer  # noqa: E402
from exity_agent.runtime import AgentRuntime  # noqa: E402


class ScriptedClient:
    def __init__(self, queue: list[LLMResponse]) -> None:
        self.queue = queue

    async def chat_stream(self, messages, tools=None, on_content=None, cancel_event=None):
        if not self.queue:
            return LLMResponse(content="Готово.", tool_calls=[])
        response = self.queue.pop(0)
        if on_content and response.content:
            text = response.content
            step = max(1, len(text) // 5)
            for i in range(0, len(text), step):
                if cancel_event is not None and cancel_event.is_set():
                    raise DeepSeekCancelled()
                await on_content(text[i : i + step])
                await asyncio.sleep(0.015)
        return response

    async def aclose(self) -> None:
        return None


async def main_async(args: argparse.Namespace) -> None:
    os.environ["DEEPSEEK_API_KEY"] = "sk-live-fake-key"
    cfg = load_config(args.data_dir)
    cfg.workspace_dir = args.workspace
    cfg.relay_url = args.relay_ws
    cfg.relay_http_url = args.relay_http
    cfg.public_relay_url = args.public_url
    cfg.remote_enabled = True
    cfg._stored.update({
        "relay_url": args.relay_ws, "relay_http_url": args.relay_http,
        "public_relay_url": args.public_url, "workspace_dir": args.workspace,
    })
    cfg.save()

    workspace = Path(args.workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "old.txt").write_text("старый файл, который удалит AI", encoding="utf-8")
    (workspace / "проект").mkdir(exist_ok=True)
    (workspace / "проект" / "readme.md").write_text("# Демо-проект\n\nСоздан для проверки файлового менеджера.\n", encoding="utf-8")
    (workspace / "hello-ai.txt").unlink(missing_ok=True)

    victim = str(workspace / "old.txt")
    queue: list[LLMResponse] = [
        LLMResponse(content="", tool_calls=[ToolCall(
            id="call_write_1", name="write_file",
            arguments=json.dumps({"path": "hello-ai.txt", "content": "# Привет от EXITY AI\n\nФайл создан ассистентом на вашем компьютере.\n"}, ensure_ascii=False),
        )]),
        LLMResponse(
            content="Готово! Я создал файл hello-ai.txt в рабочей папке. Откройте вкладку Files, чтобы посмотреть его.",
            tool_calls=[],
        ),
        LLMResponse(content="", tool_calls=[ToolCall(
            id="call_rm_1", name="powershell",
            arguments=json.dumps({"command": f"Remove-Item -LiteralPath '{victim}' -Force", "timeout_seconds": 30}, ensure_ascii=False),
        )]),
        LLMResponse(content="Файл old.txt удалён с компьютера. Задача выполнена.", tool_calls=[]),
    ]
    runtime = AgentRuntime(cfg, ai_client_factory=lambda **kw: ScriptedClient(queue))
    await runtime.start()
    panel = LocalPanelServer(runtime, port=0)
    url = panel.start()
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError, ValueError):
            pass
    print("EXITY_READY " + json.dumps({"panelUrl": url, "port": panel.port}, ensure_ascii=False), flush=True)
    try:
        await stop.wait()
    finally:
        panel.stop()
        await runtime.stop()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--relay-ws", required=True)
    parser.add_argument("--relay-http", required=True)
    parser.add_argument("--public-url", required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

