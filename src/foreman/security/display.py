"""Text that is about to be shown to a person."""

import re

# Control characters, including the escape that starts terminal sequences. Text
# from commands and agents must not be able to repaint or retitle the terminal.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(text: str) -> str:
    return _CONTROL.sub("", text)
