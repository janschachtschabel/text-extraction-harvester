"""What can go wrong with chats. No text holds what somebody has written."""

from typing import Literal

type ChatInputProblem = Literal["empty", "too_long"]


class ChatError(Exception):
    """The base of all errors of the chats."""


class ChatNotFoundError(ChatError):
    """This user has no such chat. Nobody learns that another one has it."""

    def __init__(self) -> None:
        super().__init__("no such chat")


class ChatBusyError(ChatError):
    """The chat is still answering."""

    def __init__(self) -> None:
        super().__init__("the chat is answering")


class ChatInputError(ChatError):
    """A message that cannot be sent; ``problem`` says why."""

    def __init__(self, problem: ChatInputProblem) -> None:
        super().__init__(problem)
        self.problem: ChatInputProblem = problem
