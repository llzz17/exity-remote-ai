"""Понятные пользователю ошибки локальной панели и привязки."""
from __future__ import annotations


class ActionError(RuntimeError):
    """Ошибка действия владельца в локальной панели (сообщение можно показать)."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class PairingError(ActionError):
    """Не удалось подготовить привязку телефона (relay недоступен и т.п.)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=502)

