"""Puts together what a person asked for, from the messages that a task began with.

A message from a program can wrap the real assignment in a lot of other text: old messages
that it quotes, and standard wording. Here the assignment comes first, so that it is never
the part that gets cut. A person can paste such a wrapping too, so it only decides the
order and never what is trusted.

It must never drop a message that it doesn't understand: that one is passed on as it is.
"""

import html
import re
from collections.abc import Sequence

# Claude Code sends some messages by itself, and its hooks don't say which. These are the
# marks that such messages are known to begin with.
_AUTOMATIC = re.compile(
    r"\s*(?:<(?:agent-message|ci-monitor-event|coordinator-relay|cross-session-message"
    r"|project_claude_message|relay|side-sessions-event|system-reminder|task-notification"
    r"|teammate-message|wake)[\s>]|\[auto-continue\])"
)
_NOTE = re.compile(r"<note\b[^>]*>(.*?)</note>", re.DOTALL)
_MESSAGE = re.compile(r"<message\b([^>]*)>(.*?)</message>", re.DOTALL)
_CITED = re.compile(r"<cited\b([^>]*)>(.*?)</cited>", re.DOTALL)

NOTE = "The assignment:"
MESSAGE = "The person's message:"
EARLIER = "Earlier messages from the person:"


def looks_automatic(request: str) -> bool:
    """Whether a program probably sent this, without a message from the person in it.

    It is only a guess, because a person can paste such a text too.
    """
    return _is_wrapped(request) and not _parts(request)[1]


def _is_wrapped(request: str) -> bool:
    return _AUTOMATIC.match(request) is not None


def assignment(requests: Sequence[str]) -> str:
    """Return the requests of a task as one text, with what matters most first.

    Without a message from a program, that is the requests as they are, in their order.
    """
    if not any(_is_wrapped(request) for request in requests):
        return "\n\n".join(requests)
    notes: list[str] = []
    messages: list[str] = []
    cited: list[str] = []
    for request in reversed(requests):  # the newest first
        found = _parts(request) if _is_wrapped(request) else None
        if found is None or not any(found):
            messages.append(request.strip())
            continue
        notes += found[0]
        messages += found[1]
        cited += found[2]
    parts: list[str] = []
    said: set[str] = set()
    for title, texts in ((NOTE, notes), (MESSAGE, messages), (EARLIER, cited)):
        new = [text for text in dict.fromkeys(texts) if text and text not in said]
        said.update(new)
        if new:
            parts.append("\n".join([title, "\n\n".join(new)]))
    return "\n\n".join(parts)


def _parts(request: str) -> tuple[list[str], list[str], list[str]]:
    """The notes, the person's own message and the quoted ones, each with the newest first."""
    notes = [_plain(text) for text in _NOTE.findall(request)]
    messages = [
        _plain(text) for marks, text in _MESSAGE.findall(request) if 'from="human"' in marks
    ]
    cited = [_plain(text) for marks, text in _CITED.findall(request) if 'author="user"' in marks]
    return notes[::-1], messages[::-1], cited[::-1]


def _plain(text: str) -> str:
    return html.unescape(text).strip()
