class AppError(Exception):
    """A rule was broken. `code` is also the translation key, as error.<code>."""

    status = 400

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class LoginRequired(AppError):
    status = 401


class Forbidden(AppError):
    status = 403


class TooLarge(AppError):
    status = 413


class TooMany(AppError):
    status = 429


class NotFound(AppError):
    status = 404


class Conflict(AppError):
    status = 409


class Busy(AppError):
    status = 503
