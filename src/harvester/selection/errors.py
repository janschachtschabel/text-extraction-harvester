"""What can go wrong with judgements."""


class JudgementNotFoundError(Exception):
    """There is no such judgement."""

    def __init__(self) -> None:
        super().__init__("no such judgement")


class JudgementOpenError(Exception):
    """The source has a judgement that is not over; ``judgement_id`` names it."""

    def __init__(self, judgement_id: int) -> None:
        super().__init__(f"judgement {judgement_id} is not over")
        self.judgement_id = judgement_id
