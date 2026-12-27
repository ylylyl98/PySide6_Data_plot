"""Messages for a console that cannot show every character."""
import sys


def accept_any_text():
    """Write a character that the console has no code for as an escape. Windows consoles often lack superscripts."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
