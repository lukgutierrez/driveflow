import ctypes
import logging
import os
from ctypes import wintypes
from typing import Callable

logger = logging.getLogger("drive_app.dnd")

_WM_DROPFILES = 0x0233
_WM_DESTROY = 0x0002
_WM_COPYGLOBALDATA = 0x0049
_GWL_WNDPROC = -4
_GA_ROOT = 2
_MSGFLT_ALLOW = 1


def habilitar_arrastrar_y_soltar(
    window,
    on_drop: Callable[[list[str]], None],
) -> bool:
    """
    Habilita arrastrar y soltar archivos/carpetas desde el Explorador de Windows
    hacia una ventana Tkinter/CustomTkinter usando Win32 WM_DROPFILES (64-bit safe).
    """
    if os.name != "nt":
        return False

    try:
        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32

        is_64 = ctypes.sizeof(ctypes.c_void_p) == 8
        LONG_PTR = ctypes.c_ssize_t if is_64 else ctypes.c_long
        WPARAM = ctypes.c_size_t if is_64 else ctypes.c_uint
        LPARAM = ctypes.c_ssize_t if is_64 else ctypes.c_long
        LRESULT = LONG_PTR
        HDROP = ctypes.c_size_t if is_64 else wintypes.HANDLE

        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND

        set_wnd_proc = user32.SetWindowLongPtrW if is_64 else user32.SetWindowLongW
        set_wnd_proc.argtypes = [wintypes.HWND, ctypes.c_int, LONG_PTR]
        set_wnd_proc.restype = LONG_PTR

        user32.CallWindowProcW.argtypes = [LONG_PTR, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
        user32.CallWindowProcW.restype = LRESULT

        shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
        shell32.DragAcceptFiles.restype = None

        shell32.DragQueryFileW.argtypes = [HDROP, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
        shell32.DragQueryFileW.restype = wintypes.UINT

        shell32.DragFinish.argtypes = [HDROP]
        shell32.DragFinish.restype = None

        window.update_idletasks()
        hwnd_inner = wintypes.HWND(window.winfo_id())
        hwnd_root = user32.GetAncestor(hwnd_inner, _GA_ROOT)
        hwnd_target = hwnd_root if hwnd_root else hwnd_inner

        # Permitir mensajes de arrastre en caso de elevación distinta (best-effort)
        if hasattr(user32, "ChangeWindowMessageFilterEx"):
            try:
                user32.ChangeWindowMessageFilterEx.argtypes = [
                    wintypes.HWND,
                    wintypes.UINT,
                    wintypes.DWORD,
                    ctypes.c_void_p,
                ]
                user32.ChangeWindowMessageFilterEx.restype = wintypes.BOOL
                user32.ChangeWindowMessageFilterEx(hwnd_target, _WM_DROPFILES, _MSGFLT_ALLOW, None)
                user32.ChangeWindowMessageFilterEx(hwnd_target, _WM_COPYGLOBALDATA, _MSGFLT_ALLOW, None)
            except Exception:
                pass

        shell32.DragAcceptFiles(hwnd_target, True)

        state = {"old_proc": 0, "cb": None}

        def _wnd_proc(hwnd, msg, wparam, lparam):
            if msg == _WM_DROPFILES:
                hdrop = HDROP(wparam)
                rutas: list[str] = []
                try:
                    count = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
                    for idx in range(count):
                        length = shell32.DragQueryFileW(hdrop, idx, None, 0)
                        if length > 0:
                            buf = ctypes.create_unicode_buffer(length + 1)
                            shell32.DragQueryFileW(hdrop, idx, buf, length + 1)
                            if buf.value:
                                rutas.append(buf.value)
                finally:
                    shell32.DragFinish(hdrop)

                if rutas:
                    try:
                        window.after(0, on_drop, rutas)
                    except Exception:
                        pass
                return 0

            if msg == _WM_DESTROY:
                old_p = state["old_proc"]
                if old_p:
                    try:
                        set_wnd_proc(hwnd, _GWL_WNDPROC, old_p)
                    except Exception:
                        pass
                    state["old_proc"] = 0

            return user32.CallWindowProcW(state["old_proc"], hwnd, msg, wparam, lparam)

        cb = WNDPROC(_wnd_proc)
        state["cb"] = cb
        cb_ptr = ctypes.cast(cb, ctypes.c_void_p).value
        old_proc = set_wnd_proc(hwnd_target, _GWL_WNDPROC, LONG_PTR(cb_ptr))
        state["old_proc"] = old_proc

        # Mantener referencia fuerte en la ventana para evitar recolección de basura
        window._win_dnd_state = state
        return bool(old_proc)
    except Exception as exc:
        logger.warning("No se pudo habilitar arrastrar y soltar: %s", exc)
        return False
