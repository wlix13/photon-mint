from domain.models import format_minor


class InsufficientBalance(Exception):
    def __init__(
        self,
        card_name: str,
        currency: str,
        balance_minor: int,
    ) -> None:
        self.card_name = card_name
        self.currency = currency
        self.balance_minor = balance_minor
        super().__init__(self.user_message())

    def user_message(self) -> str:
        return (
            f"Not enough balance in {self.card_name} ({self.currency}). "
            f"Current balance: {format_minor(self.balance_minor, self.currency)} {self.currency}."
        )


class PocketInUse(Exception):
    def __init__(self, names: list[str]) -> None:
        self.names = names
        super().__init__(self.user_message())

    def user_message(self) -> str:
        return "Pocket is used by active recurring items: " + ", ".join(self.names)


class NotFound(Exception):
    def __init__(self, resource: str) -> None:
        super().__init__(f"Not found: {resource}")
        self.resource = resource


class DuplicateCurrency(Exception):
    def __init__(self, currency: str) -> None:
        super().__init__(f"Pocket for {currency} already exists on this card")
        self.currency = currency
