"""Desktop notification when a run finishes or stops (macOS only; no-op elsewhere).
Moved out of generate_facts.py in step 2 of the refactor.
"""
import subprocess
import sys


def notify(message: str):
    """On macOS, show a notification and play a sound when a run finishes or stops.
    Does nothing on other systems, and never fails the run."""
    if sys.platform != "darwin":
        return
    safe = message.replace('"', "'")
    try:
        subprocess.run(["osascript", "-e",
                        f'display notification "{safe}" with title "wiki-twitter"'],
                       timeout=5, check=False)
        subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"],
                       timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        pass
