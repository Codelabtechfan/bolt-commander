"""Platform helpers shared by the app, display layer and updater."""
import os, sys


def is_android():
    """True when running inside a python-for-android / Buildozer APK.

    Older python-for-android builds still report sys.platform == 'linux', so
    we also look for the environment variables the bootstrap always sets.
    """
    if sys.platform == "android":
        return True
    return any(k in os.environ for k in ("ANDROID_ARGUMENT", "ANDROID_PRIVATE", "ANDROID_STORAGE", "PY4A_BOOTSTRAP"))
