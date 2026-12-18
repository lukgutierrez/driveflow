import logging
import math
import os
import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable

import requests

from .models import (
    ErrorArchivo,
    ProgresoTransferencia,
    ResultadoDescarga,
    ResultadoSubida,
)

logger = logging.getLogger("drive_app.transfer")

_UPLOAD_CHUNK_BYTES = 4 * 1024 * 1024  # 4 MB por hilo (6 hilos = ~24 MB RAM)
_DOWNLOAD_CHUNK_BYTES = 1024 * 1024  # 1 MB por stream
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_thread_local = threading.local()


class _TransferenciaCancelada(Exception):
    """Señal interna para abortar limpiamente una transferencia."""


# =====================================================================
# UTILIDADES
# =====================================================================

def formatear_bytes(tam: int) -> str:
    if tam < 1024:
        return f"{tam} B"
    if tam < 1024 * 1024:
        return f"{tam / 1024:.1f} KB"
    if tam < 1024 * 1024 * 1024:
        return f"{tam / (1024 * 1024):.1f} MB"
    return f"{tam / (1024 * 1024 * 1024):.2f} GB"


def formatear_tiempo(seg: float) -> str:
    total = max(0, int(round(seg)))
    if total < 60:
        return f"{total} segundos" if total != 1 else "1 segundo"
    minutos, secs = divmod(total, 60)
    if minutos < 60:
        return f"{minutos} min {secs:02d} s"
    horas, minutos = divmod(minutos, 60)
    return f"{horas} h {minutos:02d} min"


def ruta_larga_windows(ruta: str) -> str:
    """Agrega prefijo \\\\?\\ en Windows si la ruta absoluta supera 240 caracteres."""
    if os.name != "nt":
        return ruta
    abs_path = os.path.abspath(ruta)
    if abs_path.startswith("\\\\?\\") or len(abs_path) < 240:
        return abs_path
    if abs_path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + abs_path.lstrip("\\")
    return "\\\\?\\" + abs_path


def calcular_resumen_ruta(ruta: str) -> tuple[int, int]:
    """
    Calcula (cantidad_archivos, total_bytes) para un archivo o carpeta completa.
    Ignora entradas ilegibles para no interrumpir el conteo.
    """
    ruta_l = ruta_larga_windows(ruta)
    try:
        if os.path.isfile(ruta_l):
            return (1, os.path.getsize(ruta_l))
        if not os.path.isdir(ruta_l):
            return (0, 0)
    except OSError:
        return (0, 0)

    total_archivos = 0
    total_bytes = 0
    pila = [ruta_l]
    while pila:
        actual = pila.pop()
        try:
            with os.scandir(actual) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pila.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total_archivos += 1
                            total_bytes += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue

    return (total_archivos, total_bytes)


def extraer_info_enlace_drive(url_o_id: str) -> tuple[str, str]:
    """
    Analiza un enlace o ID de Google Drive y devuelve (tipo, file_id).
    Tipos posibles: 'file', 'folder', 'gdoc', 'gsheet', 'gslides', 'unknown'.
    """
    texto = (url_o_id or "").strip()
    if not texto:
        return ("unknown", "")

    if "://" not in texto and "/" not in texto and "?" not in texto:
        if re.fullmatch(r"[A-Za-z0-9_-]{10,}", texto):
            return ("file", texto)
        return ("unknown", "")

    parsed = urllib.parse.urlparse(texto)
    path = parsed.path or ""

    patrones = (
        ("folder", r"/folders/([A-Za-z0-9_-]+)"),
        ("gdoc", r"/document/d/([A-Za-z0-9_-]+)"),
        ("gsheet", r"/spreadsheets/d/([A-Za-z0-9_-]+)"),
        ("gslides", r"/presentation/d/([A-Za-z0-9_-]+)"),
        ("file", r"/file/d/([A-Za-z0-9_-]+)"),
        ("file", r"/d/([A-Za-z0-9_-]+)"),
    )
    for tipo, regex in patrones:
        m = re.search(regex, path)
        if m:
            return (tipo, m.group(1))

    qs = urllib.parse.parse_qs(parsed.query)
    if "id" in qs and qs["id"]:
        fid = qs["id"][0].strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{10,}", fid):
            return ("file", fid)

    return ("unknown", "")


def obtener_ruta_unica(carpeta: str, nombre: str) -> str:
    """Si el archivo ya existe, genera 'nombre (1).ext', 'nombre (2).ext', etc."""
    limpio = re.sub(r'[\\/:*?"<>|]', "_", nombre).strip() or "archivo_descargado"
    candidato = os.path.join(carpeta, limpio)
    if not os.path.exists(ruta_larga_windows(candidato)):
        return candidato

    stem, ext = os.path.splitext(limpio)
    indice = 1
    while True:
        nuevo = os.path.join(carpeta, f"{stem} ({indice}){ext}")
        if not os.path.exists(ruta_larga_windows(nuevo)):
            return nuevo
        indice += 1


def _traducir_error_os(exc: BaseException) -> str:
    if isinstance(exc, PermissionError):
        return "El archivo está abierto en otro programa o no tiene permiso de lectura."
    if isinstance(exc, FileNotFoundError):
        return "No se encontró el archivo o la carpeta de destino."
    if isinstance(exc, OSError):
        winerr = getattr(exc, "winerror", None)
        if winerr == 112 or getattr(exc, "errno", None) == 28:
            return (
                "Se quedó sin espacio libre tu disco C:. Libera la caché en "
                "'Otra cuenta' o usa una cuenta 'Directo a la nube' para subir sin usar espacio local."
            )
        if winerr in (32, 33):
            return "El archivo está siendo usado por otro programa."
    return str(exc)


# =====================================================================
# MOTOR DE SUBIDA (COPIA PARALELA SEGURA A DRIVEFS)
# =====================================================================

def _get_worker_buffer() -> memoryview:
    buf = getattr(_thread_local, "buf", None)
    if buf is None or len(buf) != _UPLOAD_CHUNK_BYTES:
        buf = bytearray(_UPLOAD_CHUNK_BYTES)
        _thread_local.buf = buf
    return memoryview(buf)


def _es_subcarpeta_o_igual(origen: str, destino: str) -> bool:
    try:
        orig_abs = os.path.abspath(origen)
        dest_abs = os.path.abspath(destino)
        return os.path.commonpath([orig_abs, dest_abs]) == orig_abs
    except ValueError:
        return False


def _copiar_un_archivo(
    src: str,
    dst: str,
    saltar_existentes: bool,
    cancel_event: threading.Event | None,
    on_bytes: Callable[[int], None],
) -> tuple[bool, int]:
    """
    Copia un archivo preservando fecha de modificación.
    Retorna (fue_omitido, bytes_totales_archivo).
    """
    src_l = ruta_larga_windows(src)
    dst_l = ruta_larga_windows(dst)

    src_stat = os.stat(src_l)
    tam_src = src_stat.st_size

    if saltar_existentes and os.path.exists(dst_l):
        try:
            dst_stat = os.stat(dst_l)
            if (
                dst_stat.st_size == tam_src
                and abs(dst_stat.st_mtime - src_stat.st_mtime) <= 2.0
            ):
                on_bytes(tam_src)
                return (True, tam_src)
        except OSError:
            pass

    if cancel_event and cancel_event.is_set():
        raise _TransferenciaCancelada()

    os.makedirs(ruta_larga_windows(os.path.dirname(dst)), exist_ok=True)

    if tam_src == 0:
        with open(dst_l, "wb"):
            pass
        try:
            os.utime(dst_l, (src_stat.st_atime, src_stat.st_mtime))
        except OSError:
            pass
        return (False, 0)

    mv = _get_worker_buffer()
    escritos_intento = 0
    try:
        with open(src_l, "rb", buffering=0) as fsrc, open(dst_l, "wb", buffering=0) as fdst:
            while True:
                if cancel_event and cancel_event.is_set():
                    raise _TransferenciaCancelada()
                n = fsrc.readinto(mv)
                if not n:
                    break
                fdst.write(mv[:n])
                escritos_intento += n
                on_bytes(n)

        try:
            os.utime(dst_l, (src_stat.st_atime, src_stat.st_mtime))
        except OSError:
            pass
        return (False, tam_src)
    except BaseException:
        if escritos_intento > 0:
            on_bytes(-escritos_intento)
        try:
            if os.path.exists(dst_l):
                os.remove(dst_l)
        except OSError:
            pass
        raise


def subir_elementos(
    rutas_origen: list[str],
    carpeta_destino_drive: str,
    saltar_existentes: bool = True,
    max_workers: int = 6,
    cancel_event: threading.Event | None = None,
    callback_progreso: Callable[[ProgresoTransferencia], None] | None = None,
) -> ResultadoSubida:
    """
    Sube una lista mixta de archivos y carpetas hacia la unidad o carpeta de Google Drive.
    Reintenta errores transitorios y continúa con el resto si un archivo falla.
    """
    t_inicio = time.monotonic()
    errores: list[ErrorArchivo] = []
    tareas: list[tuple[str, str, int]] = []
    carpetas_a_crear: set[str] = set()

    if not os.path.isdir(ruta_larga_windows(carpeta_destino_drive)):
        raise FileNotFoundError(
            "La carpeta de destino en Google Drive no está disponible."
        )

    dest_abs = os.path.abspath(carpeta_destino_drive)

    for origen in rutas_origen:
        orig_norm = os.path.normpath(origen)
        orig_l = ruta_larga_windows(orig_norm)

        if not os.path.exists(orig_l):
            errores.append(ErrorArchivo(orig_norm, "El archivo o carpeta ya no existe."))
            continue

        if os.path.isdir(orig_l):
            if _es_subcarpeta_o_igual(orig_norm, dest_abs):
                errores.append(
                    ErrorArchivo(
                        orig_norm,
                        "No se puede copiar una carpeta dentro de sí misma.",
                    )
                )
                continue

            nombre_carpeta = os.path.basename(orig_norm.rstrip("\\/")) or "Carpeta"
            raiz_dst = os.path.join(dest_abs, nombre_carpeta)
            carpetas_a_crear.add(raiz_dst)

            for root, dirs, files in os.walk(orig_l):
                # Quitar prefijo \\?\ para calcular rutas relativas limpias
                root_clean = root[4:] if root.startswith("\\\\?\\") else root
                rel = os.path.relpath(root_clean, os.path.abspath(orig_norm))
                carpeta_actual_dst = (
                    raiz_dst if rel == "." else os.path.join(raiz_dst, rel)
                )
                carpetas_a_crear.add(carpeta_actual_dst)
                for d in dirs:
                    carpetas_a_crear.add(os.path.join(carpeta_actual_dst, d))
                for fname in files:
                    full_src = os.path.join(root_clean, fname)
                    full_dst = os.path.join(carpeta_actual_dst, fname)
                    try:
                        tam = os.path.getsize(ruta_larga_windows(full_src))
                        tareas.append((full_src, full_dst, tam))
                    except OSError as exc:
                        errores.append(ErrorArchivo(full_src, _traducir_error_os(exc)))
        else:
            full_dst = os.path.join(dest_abs, os.path.basename(orig_norm))
            try:
                tam = os.path.getsize(orig_l)
                tareas.append((orig_norm, full_dst, tam))
            except OSError as exc:
                errores.append(ErrorArchivo(orig_norm, _traducir_error_os(exc)))

    for carpeta_dir in sorted(carpetas_a_crear, key=len):
        if cancel_event and cancel_event.is_set():
            break
        try:
            os.makedirs(ruta_larga_windows(carpeta_dir), exist_ok=True)
        except OSError as exc:
            errores.append(ErrorArchivo(carpeta_dir, _traducir_error_os(exc)))

    total_archivos = len(tareas)
    total_bytes = sum(t[2] for t in tareas)

    if total_archivos == 0 or (cancel_event and cancel_event.is_set()):
        return ResultadoSubida(
            completados=0,
            omitidos=0,
            total_archivos=total_archivos,
            bytes_transferidos=0,
            duracion_seg=max(0.01, time.monotonic() - t_inicio),
            carpeta_destino=dest_abs,
            cancelado=bool(cancel_event and cancel_event.is_set()),
            errores=errores,
        )

    lock = threading.Lock()
    bytes_copiados = 0
    archivos_procesados = 0
    completados = 0
    omitidos = 0
    cancelado = False
    archivo_actual = os.path.basename(tareas[0][0])

    t_prev = t_inicio
    t_ui_prev = 0.0
    bytes_prev = 0
    v_suave = 0.0

    def _emitir_progreso(forzar: bool = False):
        nonlocal t_prev, t_ui_prev, bytes_prev, v_suave
        t_now = time.monotonic()
        dt = t_now - t_prev
        if dt >= 0.2:
            inst = ((bytes_copiados - bytes_prev) / (1024 * 1024)) / dt
            inst = max(0.0, inst)
            v_suave = 0.7 * v_suave + 0.3 * inst if v_suave > 0 else inst
            t_prev = t_now
            bytes_prev = bytes_copiados

        if callback_progreso and (forzar or (t_now - t_ui_prev >= 0.1)):
            t_ui_prev = t_now
            rem = max(0, total_bytes - bytes_copiados)
            eta = rem / (v_suave * 1024 * 1024) if v_suave > 0.05 else 0.0
            callback_progreso(
                ProgresoTransferencia(
                    actual_bytes=min(bytes_copiados, total_bytes),
                    total_bytes=total_bytes,
                    velocidad_mbs=v_suave,
                    eta_seg=eta,
                    archivos_completados=archivos_procesados,
                    total_archivos=total_archivos,
                    archivo_actual=archivo_actual,
                )
            )

    def _on_bytes(delta: int):
        nonlocal bytes_copiados
        with lock:
            bytes_copiados = max(0, bytes_copiados + delta)
            _emitir_progreso(forzar=False)

    def _procesar_item(src: str, dst: str) -> tuple[bool, int]:
        nonlocal archivo_actual
        with lock:
            archivo_actual = os.path.basename(src)

        ultimo_error: Exception | None = None
        for intento in range(3):
            if cancel_event and cancel_event.is_set():
                raise _TransferenciaCancelada()
            try:
                return _copiar_un_archivo(
                    src,
                    dst,
                    saltar_existentes=saltar_existentes,
                    cancel_event=cancel_event,
                    on_bytes=_on_bytes,
                )
            except _TransferenciaCancelada:
                raise
            except (OSError, PermissionError) as exc:
                ultimo_error = exc
                if intento < 2:
                    time.sleep(0.35)
        assert ultimo_error is not None
        raise ultimo_error

    hilos = min(max(1, max_workers), total_archivos)
    with ThreadPoolExecutor(max_workers=hilos) as executor:
        futuros = {
            executor.submit(_procesar_item, src, dst): (src, dst)
            for src, dst, _ in tareas
        }
        for fut in as_completed(futuros):
            src, _ = futuros[fut]
            try:
                fue_omitido, _ = fut.result()
                with lock:
                    archivos_procesados += 1
                    if fue_omitido:
                        omitidos += 1
                    else:
                        completados += 1
                    _emitir_progreso(forzar=False)
            except _TransferenciaCancelada:
                cancelado = True
            except Exception as exc:
                logger.warning("Error subiendo %s: %s", src, exc)
                with lock:
                    archivos_procesados += 1
                    errores.append(ErrorArchivo(src, _traducir_error_os(exc)))

    with lock:
        _emitir_progreso(forzar=True)

    return ResultadoSubida(
        completados=completados,
        omitidos=omitidos,
        total_archivos=total_archivos,
        bytes_transferidos=min(bytes_copiados, total_bytes),
        duracion_seg=max(0.01, time.monotonic() - t_inicio),
        carpeta_destino=dest_abs,
        cancelado=cancelado or bool(cancel_event and cancel_event.is_set()),
        errores=errores,
    )


# =====================================================================
# MOTOR DE DESCARGA (MULTI-STREAM SEGURO CON .part)
# =====================================================================

def _nombre_desde_headers(response: requests.Response, fallback: str) -> str:
    cd = response.headers.get("content-disposition", "")
    if cd:
        m_utf8 = re.search(r"filename\*=UTF-8''([^;]+)", cd, flags=re.IGNORECASE)
        if m_utf8:
            return urllib.parse.unquote(m_utf8.group(1)).strip()

        m_basic = re.search(r'filename="?([^";]+)"?', cd, flags=re.IGNORECASE)
        if m_basic:
            return m_basic.group(1).strip()
    return fallback


def _descargar_rango_worker(
    url: str,
    cookies: dict[str, str],
    headers: dict[str, str],
    ruta_part: str,
    start: int,
    end: int,
    cancel_event: threading.Event | None,
    on_bytes: Callable[[int], None],
) -> None:
    escrito = 0
    total_rango = end - start + 1

    for intento in range(3):
        if cancel_event and cancel_event.is_set():
            raise _TransferenciaCancelada()

        req_headers = dict(headers)
        req_headers["Range"] = f"bytes={start + escrito}-{end}"

        try:
            with requests.get(
                url,
                cookies=cookies,
                headers=req_headers,
                stream=True,
                timeout=30,
            ) as r:
                r.raise_for_status()
                with open(ruta_larga_windows(ruta_part), "r+b") as fh:
                    fh.seek(start + escrito)
                    for chunk in r.iter_content(chunk_size=_DOWNLOAD_CHUNK_BYTES):
                        if cancel_event and cancel_event.is_set():
                            raise _TransferenciaCancelada()
                        if chunk:
                            faltante = total_rango - escrito
                            bloque = chunk[:faltante] if len(chunk) > faltante else chunk
                            fh.write(bloque)
                            escrito += len(bloque)
                            on_bytes(len(bloque))
                            if escrito >= total_rango:
                                return
            if escrito >= total_rango:
                return
        except _TransferenciaCancelada:
            raise
        except requests.RequestException as exc:
            if intento >= 2:
                raise exc
            time.sleep(0.5 * (intento + 1))


def descargar_desde_enlace(
    url_o_id: str,
    carpeta_destino: str,
    num_hilos: int = 8,
    cancel_event: threading.Event | None = None,
    callback_progreso: Callable[[ProgresoTransferencia], None] | None = None,
) -> ResultadoDescarga:
    """
    Descarga un archivo público de Google Drive por enlace o ID.
    Usa archivo temporal .part, valida que no sea HTML de error y soporta cancelación.
    """
    t_inicio = time.monotonic()
    tipo, file_id = extraer_info_enlace_drive(url_o_id)

    if tipo == "unknown" or not file_id:
        return ResultadoDescarga(
            ok=False,
            error="El enlace no parece ser de Google Drive. Verifica que lo hayas copiado completo.",
        )

    if tipo == "folder":
        return ResultadoDescarga(
            ok=False,
            error=(
                "Este enlace es una carpeta de Google Drive. "
                "Por ahora solo se pueden descargar enlaces de archivos individuales."
            ),
        )

    try:
        os.makedirs(ruta_larga_windows(carpeta_destino), exist_ok=True)
    except OSError as exc:
        return ResultadoDescarga(
            ok=False,
            error=f"No se pudo acceder a la carpeta de destino: {_traducir_error_os(exc)}",
        )

    session = requests.Session()
    base_headers = {"User-Agent": _USER_AGENT}
    session.headers.update(base_headers)

    ruta_part = ""
    resp: requests.Response | None = None

    try:
        if tipo in ("gdoc", "gsheet", "gslides"):
            export_map = {
                "gdoc": ("https://docs.google.com/document/d/{id}/export?format=pdf", f"documento_{file_id}.pdf"),
                "gsheet": ("https://docs.google.com/spreadsheets/d/{id}/export?format=xlsx", f"hoja_{file_id}.xlsx"),
                "gslides": ("https://docs.google.com/presentation/d/{id}/export?format=pdf", f"presentacion_{file_id}.pdf"),
            }
            url_tpl, fallback_name = export_map[tipo]
            resp = session.get(url_tpl.format(id=file_id), stream=True, timeout=30)
        else:
            fallback_name = f"archivo_drive_{file_id}"
            url_directa = "https://drive.usercontent.google.com/download"
            params = {"id": file_id, "export": "download", "confirm": "t"}
            resp = session.get(url_directa, params=params, stream=True, timeout=30)

            if "text/html" in resp.headers.get("content-type", "").lower():
                html_text = resp.text
                resp.close()

                m_confirm = re.search(
                    r'name=["\']confirm["\']\s+value=["\']([^"\']+)["\']',
                    html_text,
                )
                m_uuid = re.search(
                    r'name=["\']uuid["\']\s+value=["\']([^"\']+)["\']',
                    html_text,
                )
                confirm_tok = m_confirm.group(1) if m_confirm else None
                uuid_tok = m_uuid.group(1) if m_uuid else None

                if not confirm_tok:
                    for k, v in session.cookies.items():
                        if k.startswith("download_warning"):
                            confirm_tok = v
                            break

                if confirm_tok:
                    params = {"id": file_id, "export": "download", "confirm": confirm_tok}
                    if uuid_tok:
                        params["uuid"] = uuid_tok
                    resp = session.get(url_directa, params=params, stream=True, timeout=30)

        if resp.status_code not in (200, 206):
            return ResultadoDescarga(
                ok=False,
                error=(
                    f"Google Drive rechazó la descarga (código {resp.status_code}). "
                    "Asegúrate de que el archivo sea público ('Cualquier persona con el enlace')."
                ),
            )

        content_type = resp.headers.get("content-type", "").lower()
        if "text/html" in content_type:
            return ResultadoDescarga(
                ok=False,
                error=(
                    "No se pudo descargar el archivo. Puede ser privado, haber sido eliminado "
                    "o haber superado el límite de descargas de Google Drive."
                ),
            )

        nombre_archivo = _nombre_desde_headers(resp, fallback_name)
        ruta_final = obtener_ruta_unica(carpeta_destino, nombre_archivo)
        ruta_part = f"{ruta_final}.part"

        tam_total = 0
        if "content-length" in resp.headers:
            try:
                tam_total = int(resp.headers["content-length"])
            except ValueError:
                tam_total = 0

        soporta_rangos = "bytes" in resp.headers.get("accept-ranges", "").lower()
        url_final = resp.url
        cookies_final = session.cookies.get_dict()

        lock = threading.Lock()
        descargados = 0
        t_prev = t_inicio
        t_ui_prev = 0.0
        bytes_prev = 0
        v_suave = 0.0
        nombre_corto = os.path.basename(ruta_final)

        def _emitir_progreso(forzar: bool = False):
            nonlocal t_prev, t_ui_prev, bytes_prev, v_suave
            t_now = time.monotonic()
            dt = t_now - t_prev
            if dt >= 0.2:
                inst = max(0.0, ((descargados - bytes_prev) / (1024 * 1024)) / dt)
                v_suave = 0.7 * v_suave + 0.3 * inst if v_suave > 0 else inst
                t_prev = t_now
                bytes_prev = descargados

            if callback_progreso and (forzar or (t_now - t_ui_prev >= 0.1)):
                t_ui_prev = t_now
                rem = max(0, tam_total - descargados) if tam_total > 0 else 0
                eta = rem / (v_suave * 1024 * 1024) if v_suave > 0.05 and tam_total > 0 else 0.0
                callback_progreso(
                    ProgresoTransferencia(
                        actual_bytes=descargados,
                        total_bytes=tam_total,
                        velocidad_mbs=v_suave,
                        eta_seg=eta,
                        archivos_completados=0,
                        total_archivos=1,
                        archivo_actual=nombre_corto,
                    )
                )

        def _on_bytes(n: int):
            nonlocal descargados
            with lock:
                descargados += n
                _emitir_progreso(forzar=False)

        if soporta_rangos and tam_total > 10 * 1024 * 1024 and num_hilos > 1:
            resp.close()
            resp = None

            with open(ruta_larga_windows(ruta_part), "wb") as fh:
                fh.seek(tam_total - 1)
                fh.write(b"\0")

            part_size = math.ceil(tam_total / num_hilos)
            rangos: list[tuple[int, int]] = []
            for i in range(num_hilos):
                s_b = i * part_size
                e_b = min(s_b + part_size - 1, tam_total - 1)
                if s_b <= e_b:
                    rangos.append((s_b, e_b))

            with ThreadPoolExecutor(max_workers=len(rangos)) as ex:
                futuros = [
                    ex.submit(
                        _descargar_rango_worker,
                        url_final,
                        cookies_final,
                        base_headers,
                        ruta_part,
                        s_b,
                        e_b,
                        cancel_event,
                        _on_bytes,
                    )
                    for s_b, e_b in rangos
                ]
                for fut in as_completed(futuros):
                    fut.result()
        else:
            with open(ruta_larga_windows(ruta_part), "wb") as fh:
                for chunk in resp.iter_content(chunk_size=_DOWNLOAD_CHUNK_BYTES):
                    if cancel_event and cancel_event.is_set():
                        raise _TransferenciaCancelada()
                    if chunk:
                        fh.write(chunk)
                        _on_bytes(len(chunk))

        if cancel_event and cancel_event.is_set():
            raise _TransferenciaCancelada()

        if resp is not None:
            resp.close()
            resp = None

        os.replace(ruta_larga_windows(ruta_part), ruta_larga_windows(ruta_final))
        ruta_part = ""

        with lock:
            _emitir_progreso(forzar=True)

        return ResultadoDescarga(
            ok=True,
            ruta_archivo=ruta_final,
            bytes_descargados=descargados,
            duracion_seg=max(0.01, time.monotonic() - t_inicio),
        )

    except _TransferenciaCancelada:
        return ResultadoDescarga(
            ok=False,
            cancelado=True,
            duracion_seg=max(0.01, time.monotonic() - t_inicio),
            error="Descarga cancelada.",
        )
    except requests.RequestException as exc:
        logger.warning("Error de red descargando %s: %s", file_id, exc)
        return ResultadoDescarga(
            ok=False,
            duracion_seg=max(0.01, time.monotonic() - t_inicio),
            error="Error de conexión al descargar. Verifica tu internet e intenta nuevamente.",
        )
    except Exception as exc:
        logger.exception("Error inesperado descargando %s", file_id)
        return ResultadoDescarga(
            ok=False,
            duracion_seg=max(0.01, time.monotonic() - t_inicio),
            error=_traducir_error_os(exc),
        )
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        session.close()
        if ruta_part and os.path.exists(ruta_larga_windows(ruta_part)):
            try:
                os.remove(ruta_larga_windows(ruta_part))
            except OSError:
                pass
