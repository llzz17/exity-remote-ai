"""Подтверждение опасных действий владельцем на смартфоне."""
from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

logger = logging.getLogger("exity.approval")

APPROVAL_TIMEOUT_SECONDS = 120.0
MAX_DETAIL_CHARS = 4000


@dataclass
class PendingApproval:
    id: str
    future: asyncio.Future[bool]
    created_at: float
    kind: str
    title: str
    context_id: str | None = None


class ApprovalManager:
    """Отправляет approval_request на телефон и ждёт approval_decision.

    Если ни один телефон не подключён (is_available() == False), запрос
    отклоняется немедленно и событие не отправляется.
    """

    def __init__(
        self,
        send_request: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        timeout_seconds: float = APPROVAL_TIMEOUT_SECONDS,
        is_available: Callable[[], bool] | None = None,
        audit: Callable[[str, str, dict[str, Any] | None], None] | None = None,
    ) -> None:
        self._send_request = send_request
        self._timeout = timeout_seconds
        self._is_available = is_available or (lambda: True)
        self._audit = audit
        self._pending: dict[str, PendingApproval] = {}
        self._counter = 0

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    def _log(self, kind: str, summary: str, meta: dict[str, Any] | None = None) -> None:
        if self._audit is not None:
            try:
                self._audit(kind, summary, meta)
            except Exception:  # аудит не должен ломать подтверждения
                logger.exception("Ошибка записи аудита подтверждения")

    async def request(
        self,
        *,
        kind: str,
        title: str,
        detail: str,
        risk: str = "high",
        tool: str | None = None,
        args_preview: str | None = None,
        context_id: str | None = None,
    ) -> bool:
        if not self._is_available():
            logger.info("Подтверждение %s отклонено: телефон не подключён или доступ выключен", kind)
            self._log("approval_unavailable", title, {"kind": kind, "tool": tool, "context_id": context_id})
            return False

        self._counter += 1
        approval_id = f"apr_{secrets.token_hex(8)}"
        loop = asyncio.get_running_loop()
        future: asyncio.Future[bool] = loop.create_future()
        pending = PendingApproval(
            id=approval_id, future=future, created_at=time.time(),
            kind=kind, title=title, context_id=context_id,
        )
        self._pending[approval_id] = pending
        expires_at = int((time.time() + self._timeout) * 1000)
        clean_detail = (detail or "").strip()
        if len(clean_detail) > MAX_DETAIL_CHARS:
            clean_detail = clean_detail[: MAX_DETAIL_CHARS - 1] + "…"
        event: dict[str, Any] = {
            "t": "approval_request",
            "id": approval_id,
            "kind": kind,
            "title": title[:200],
            "detail": clean_detail,
            "risk": risk if risk in ("low", "medium", "high") else "high",
            "expiresAt": expires_at,
        }
        if tool:
            event["tool"] = tool
        if context_id:
            event["contextId"] = context_id
        self._log("approval_requested", title[:200], {"kind": kind, "tool": tool, "context_id": context_id, "id": approval_id})
        try:
            await self._send_request(event)
        except Exception:
            logger.exception("Не удалось отправить approval_request")
            self._pending.pop(approval_id, None)
            return False

        try:
            approved = await asyncio.wait_for(future, timeout=self._timeout)
        except asyncio.TimeoutError:
            logger.info("Подтверждение %s истекло по таймауту", approval_id)
            self._log("approval_timeout", title[:200], {"id": approval_id})
            approved = False
        except asyncio.CancelledError:
            self._pending.pop(approval_id, None)
            raise
        finally:
            self._pending.pop(approval_id, None)

        self._log(
            "approval_decision",
            f"{title[:160]} — {'разрешено' if approved else 'отклонено'}",
            {"id": approval_id, "approved": bool(approved), "kind": kind, "tool": tool, "context_id": context_id},
        )
        return bool(approved)

    def handle_decision(self, approval_id: Any, approved: Any) -> bool:
        """true, если решение относилось к ожидающему подтверждению."""
        if not isinstance(approval_id, str):
            return False
        pending = self._pending.get(approval_id)
        if pending is None or pending.future.done():
            return False
        if approved is not True and approved is not False:
            return False
        pending.future.set_result(bool(approved))
        return True

    def deny_all(self, reason: str = "cancelled") -> int:
        """Немедленно отклонить все ожидающие подтверждения."""
        count = 0
        for pending in list(self._pending.values()):
            if not pending.future.done():
                pending.future.set_result(False)
                count += 1
                self._log("approval_cancelled", pending.title[:200], {"id": pending.id, "reason": reason})
        return count

