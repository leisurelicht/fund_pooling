"""Application errors shared by ledger operations, independent of HTTP."""


class BusinessError(Exception):
    """An expected refusal with a message or field-specific details."""

    def __init__(self, detail: str | dict[str, str]) -> None:
        """Retain field-level errors for any caller, including a command or API."""
        super().__init__(detail)
        self.detail = detail


class InvalidInputError(BusinessError):
    """The proposed facts violate a business rule."""


class ConflictError(BusinessError):
    """An operation conflicts with facts already recorded."""


class MissingRecordError(BusinessError):
    """No matching record exists in the current owner's scope."""
