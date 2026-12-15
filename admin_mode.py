# SPDX-License-Identifier: GPL-3.0-only
"""Check the current Windows token each time an administrative action is requested."""
import ctypes
import sys


def allowed():
    if sys.platform != 'win32':
        return False
    try:
        # Membership must be enabled in the effective token, including under UAC.
        return bool(ctypes.WinDLL('shell32').IsUserAnAdmin())
    except (AttributeError, OSError):
        return False
