"""PROTOTYPE: VER-1 on macOS: null EXC_CRASH | EXC_CORPSE_NOTIFY so no ReportCrash report or dialog is written.
Exception ports are inherited by every process the supervisor starts; return codes are unchanged."""
import ctypes
import platform
import sys


def null_crash_ports():
    if sys.platform != "darwin":
        return "n/a"
    libc = ctypes.CDLL(None)
    task = ctypes.c_uint.in_dll(libc, "mach_task_self_")
    flavor = 5 if platform.machine() == "arm64" else 13  # THREAD_STATE_NONE
    kr = libc.task_set_exception_ports(task, (1 << 10) | (1 << 13), 0, 1, flavor)
    return "nulled" if kr == 0 else f"failed (kern_return {kr})"
