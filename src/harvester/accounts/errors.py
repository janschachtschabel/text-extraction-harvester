"""What can go wrong with accounts. No text holds a name, a password, a code or a token."""


class AccountError(Exception):
    """The base of all errors of the accounts."""


class SetupClosedError(AccountError):
    """The setup is not open: an account exists, or its window after the start has passed."""

    def __init__(self) -> None:
        super().__init__("the setup is closed")


class SetupCodeError(AccountError):
    """``SETUP_CODE`` is set and the given code does not match."""

    def __init__(self) -> None:
        super().__init__("the setup code is wrong")


class NameInvalidError(AccountError):
    """The name is empty, too long or holds a character that is not allowed."""

    def __init__(self) -> None:
        super().__init__("the name is not allowed")


class NameTakenError(AccountError):
    """Another user has this name; upper and lower case count as the same."""

    def __init__(self) -> None:
        super().__init__("the name is taken")


class PasswordRuleError(AccountError):
    """The new password is too short or too long."""


class PasswordUnchangedError(AccountError):
    """The new password is the current one."""

    def __init__(self) -> None:
        super().__init__("the new password is the current one")


class LoginFailedError(AccountError):
    """The name is unknown, the password is wrong or the user is deactivated; never says which."""

    def __init__(self) -> None:
        super().__init__("the login failed")


class TooManyAttemptsError(AccountError):
    """Too many failed attempts; the next one is possible in ``retry_after`` seconds."""

    def __init__(self, retry_after: int) -> None:
        super().__init__(f"too many attempts, try again in {retry_after} s")
        self.retry_after = retry_after


class LastAdminError(AccountError):
    """The change would leave no active admin."""

    def __init__(self) -> None:
        super().__init__("the last active admin must stay")


class OwnAccountError(AccountError):
    """Nobody removes the own account."""

    def __init__(self) -> None:
        super().__init__("the own account cannot be removed")


class StillActiveError(AccountError):
    """Only a deactivated user can be removed."""

    def __init__(self) -> None:
        super().__init__("the user has to be deactivated first")


class UserNotFoundError(AccountError):
    """There is no such user."""

    def __init__(self) -> None:
        super().__init__("no such user")


class BusyError(AccountError):
    """Too many passwords are being checked at this moment; a later try can succeed."""

    def __init__(self) -> None:
        super().__init__("the service is busy, try again in a moment")
