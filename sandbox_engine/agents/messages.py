"""What a model turn looks like to the team, whichever model produced it."""

from __future__ import annotations

from typing import Callable, NamedTuple


class ToolCall(NamedTuple):
    id: str
    name: str
    arguments: str  # JSON, as the model wrote it


class Reply(NamedTuple):
    content: str
    calls: list[ToolCall]


#: ``(role, messages, tool_schemas) -> Reply``. ``role`` is "main" or a specialist's name.
Model = Callable[[str, list, list], Reply]
