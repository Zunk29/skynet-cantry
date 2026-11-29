"""Safe application errors: adapters must not expose underlying exceptions."""

from .dto import ErrorCode


class AppError(Exception):
    def __init__(self, status: int, code: ErrorCode | str, message: str):
        self.status = status
        self.code = ErrorCode(code)
        self.message = message
        super().__init__(message)


def not_found() -> AppError:
    return AppError(404, ErrorCode.NOT_FOUND, "Объект не найден")


def forbidden() -> AppError:
    return AppError(403, ErrorCode.FORBIDDEN, "Операция недоступна")


def conflict() -> AppError:
    return AppError(409, ErrorCode.CONFLICT, "Конфликт состояния")
