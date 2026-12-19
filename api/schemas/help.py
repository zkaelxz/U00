"""api/schemas/help.py -- Help's Ask: a question about using the app, answered from the user guide."""

from typing import List

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["HelpChatTurn", "HelpAskRequest", "HelpAnswer"]


class HelpChatTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=20_000)


class HelpAskRequest(BaseModel):
    """The question and the turns before it. Nothing else is taken: the guide text the answer is
    grounded in and the engine are chosen by the server, so an account's paid engine can only be
    asked about the guide."""
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=2000)
    chat_history: List[HelpChatTurn] = Field(default_factory=list, max_length=40)


class HelpAnswer(BaseModel):
    # Plain text from the engine: shown as text, never as markup or a link.
    answer: str
    # Guide ids the answer rests on, each one a part the server sent to the engine.
    section_ids: List[str]
    # False when the guide does not answer the question (the engine said so, or nothing matched).
    covered: bool
