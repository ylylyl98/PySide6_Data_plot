"""Run the unattended export of a PL scan in a process of its own, with a low priority.

A scan takes a minute and all of one core. In this process it would hold up the page, and at a normal priority the
measurement. The export is the one of "Export all slices", with the settings that the page has for a newly opened scan.
"""
from __future__ import annotations

import os
from time import monotonic

_STOP_SECONDS = 5   # until a process that does not react is ended


def export_values(data, path, ranges):
    """The parameters with which the page exports a scan that was just opened."""
    from core.megasweep.workflow import match_cut_axis
    from ui_qt.quick.megasweep_bridge import _ratio_unknown, _resolve_ratio, _settle_cut, _settle_peak_groups, effective_values
    from ui_qt.quick.megasweep_peaks import use_known_range
    from ui_qt.quick.megasweep_state import new_state
    state = new_state("PL")
    values = effective_values(state["values"], state["background_groups"])
    use_known_range(data, values, ranges)
    _resolve_ratio(data, path, values)
    _settle_peak_groups(data, values, _ratio_unknown(data, values, True, False), False)
    match_cut_axis(data, values)
    _settle_cut(data, values)
    del values["last_map_view"]
    return values


def _lower_priority():
    """Also for FFmpeg, which this process starts."""
    if os.name == "nt":
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetPriorityClass.argtypes = ctypes.c_void_p, ctypes.c_uint32
        kernel.SetPriorityClass(kernel.GetCurrentProcess(), 0x4000)   # BELOW_NORMAL_PRIORITY_CLASS
    else:
        os.nice(10)


def _child(answer, stop, item, same_scale, ranges):
    from multiprocessing import parent_process
    from core.megasweep.auto_export import Unfit, check_complete, export
    from core.megasweep.workflow import load_dataset
    parent = parent_process()

    def cancelled():
        return stop.is_set() or parent is not None and not parent.is_alive()
    try:
        _lower_priority()
        data = load_dataset(item.path, "PL", retain_tables=False)
        check_complete(data, item.points)
        info = item.path.stat()
        if (info.st_size, info.st_mtime_ns) != item.stamp:
            raise RuntimeError("The measurement was changed after it was loaded.")
        paths = export(item, data, export_values(data, item.path, ranges), same_scale=same_scale, cancelled=cancelled)
        answer.send(("saved", [str(path) for path in paths]))
    except Unfit as exc:
        answer.send(("unfit", str(exc)))
    except InterruptedError:
        answer.send(("cancelled", ""))
    except Exception as exc:
        answer.send(("failed", str(exc) or type(exc).__name__))
    finally:
        answer.close()


def run(item, *, same_scale=True, ranges=None, cancellation=None):
    """The saved paths. Raises Unfit for a scan with gaps and LoadCancelled if it was stopped."""
    from multiprocessing import get_context
    from pathlib import Path
    from core.load_cancellation import LoadCancelled
    from core.megasweep.auto_export import Unfit
    context = get_context("spawn")
    receive, send = context.Pipe(duplex=False)
    stop = context.Event()
    process = context.Process(target=_child, args=(send, stop, item, same_scale, ranges or {}), name="dptk-megasweep-auto", daemon=True)
    process.start()
    send.close()
    stopped = None
    try:
        while not receive.poll(.1):
            if cancellation is not None and cancellation.cancelled:
                stop.set()
                stopped = stopped or monotonic()
                if monotonic() - stopped > _STOP_SECONDS:
                    process.terminate()   # What it left is hidden, and the next export goes on with it.
                    raise LoadCancelled()
        try:
            kind, value = receive.recv()
        except EOFError:
            raise RuntimeError("The export ended unexpectedly.") from None
    finally:
        receive.close()
        process.join(_STOP_SECONDS)
        if process.is_alive(): process.terminate(); process.join()
    if kind == "unfit": raise Unfit(value)
    if kind == "cancelled": raise LoadCancelled()
    if kind == "failed": raise RuntimeError(value)
    return [Path(path) for path in value]
