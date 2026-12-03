"""Is this process running with administrator rights?"""

import ctypes


def is_elevated() -> bool:
    """True if Windows says this process holds administrator rights.

    If Windows cannot be asked, the answer is "yes": it is safer to refuse than to
    run with rights nobody knows about.
    """
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined,unused-ignore]
    except (AttributeError, OSError):
        return True
