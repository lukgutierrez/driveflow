import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Callable

import requests

from .config import BASE_DIR, RCLONE_CONF_FILE, cargar_config, guardar_config
from .models import (
    CuentaDrive,
    CuotaDrive,
    ErrorArchivo,
    ProgresoTransferencia,
    ResultadoSubida,
)
from .transfer import calcular_resumen_ruta

logger = logging.getLogger("drive_app.rclone")

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def localizar_rclone() -> str:
    """Busca rclone.exe en la carpeta de la app, en PATH o en WinGet."""
    local_exe = os.path.join(BASE_DIR, "rclone.exe")
    if os.path.isfile(local_exe):
        return local_exe

    en_path = shutil.which("rclone")
    if en_path and os.path.isfile(en_path):
        return en_path

    winget_link = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links\rclone.exe")
    if os.path.isfile(winget_link):
        return winget_link

    return ""


def _sanitizar_remote_id(email: str) -> str:
    limpio = re.sub(r"[^a-zA-Z0-9]+", "_", (email or "cuenta").strip().lower()).strip("_")
    return f"gdrive_{limpio[:48]}" if limpio else "gdrive_cuenta"


def _extraer_token_authorize(salida: str) -> dict | None:
    """Extrae el JSON del token OAuth impreso por `rclone authorize drive`."""
    if not salida:
        return None

    m_block = re.search(r"--->\s*(\{.*?\})\s*<---", salida, flags=re.DOTALL)
    candidatos = [m_block.group(1)] if m_block else []

    for m in re.finditer(r"\{[^{}]*\"access_token\"[^{}]*\}", salida, flags=re.DOTALL):
        candidatos.append(m.group(0))

    for cand in candidatos:
        try:
            data = json.loads(cand)
            if isinstance(data, dict) and data.get("access_token"):
                return data
        except ValueError:
            continue

    return None


def _parsear_linea_json_rclone(linea: str) -> dict | None:
    texto = (linea or "").strip()
    if not texto.startswith("{"):
        return None
    try:
        obj = json.loads(texto)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        return None


def _obtener_email_desde_token(access_token: str) -> tuple[str, str]:
    try:
        resp = requests.get(
            "https://www.googleapis.com/drive/v3/about",
            params={"fields": "user(emailAddress,displayName)"},
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=15,
        )
        if resp.status_code == 200:
            user = resp.json().get("user", {})
            email = str(user.get("emailAddress", "")).strip().lower()
            nombre = str(user.get("displayName", "")).strip()
            return (email, nombre)
    except requests.RequestException as exc:
        logger.warning("No se pudo obtener email desde Drive API: %s", exc)
    return ("", "")


def _guardar_cuenta_nube_config(remote_id: str, email: str, nombre: str = "") -> None:
    cfg = cargar_config()
    lista = [
        item
        for item in cfg.get("cuentas_nube", [])
        if isinstance(item, dict) and item.get("remote_id") != remote_id
    ]
    lista.append({"remote_id": remote_id, "email": email, "nombre": nombre})
    cfg["cuentas_nube"] = lista
    guardar_config(cfg)


def listar_cuentas_rclone() -> list[CuentaDrive]:
    """Lista las cuentas directas a la nube configuradas y presentes en rclone_cuentas.conf."""
    exe = localizar_rclone()
    if not exe or not os.path.exists(RCLONE_CONF_FILE):
        return []

    remotes_activos: set[str] = set()
    try:
        res = subprocess.run(
            [exe, "listremotes", "--config", RCLONE_CONF_FILE],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=10,
            creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode == 0:
            for linea in res.stdout.splitlines():
                nombre = linea.strip().rstrip(":")
                if nombre:
                    remotes_activos.add(nombre)
    except Exception as exc:
        logger.warning("Error listando remotes de rclone: %s", exc)
        return []

    if not remotes_activos:
        return []

    cfg = cargar_config()
    cuentas: list[CuentaDrive] = []
    vistos: set[str] = set()

    for item in cfg.get("cuentas_nube", []):
        rid = str(item.get("remote_id", "")).strip()
        email = str(item.get("email", "")).strip() or rid
        if rid and rid in remotes_activos and rid not in vistos:
            vistos.add(rid)
            cuentas.append(
                CuentaDrive(
                    email=email,
                    disco="",
                    ruta="",
                    etiqueta="Directo a la nube",
                    tipo="rclone",
                    remote_id=rid,
                )
            )

    for rid in sorted(remotes_activos - vistos):
        cuentas.append(
            CuentaDrive(
                email=rid,
                disco="",
                ruta="",
                etiqueta="Directo a la nube",
                tipo="rclone",
                remote_id=rid,
            )
        )

    return cuentas


def conectar_cuenta_google_rclone(
    cancel_event: threading.Event | None = None,
    timeout_seg: int = 180,
) -> CuentaDrive:
    """
    Abre el inicio de sesión oficial de Google en el navegador usando `rclone authorize drive`,
    detecta el correo real y guarda la cuenta de forma aislada en `rclone_cuentas.conf`.
    """
    exe = localizar_rclone()
    if not exe:
        raise RuntimeError(
            "No encontramos el motor rclone en tu computadora. "
            "Instálalo con 'winget install Rclone.Rclone' o coloca rclone.exe en la carpeta de la app."
        )

    proc = subprocess.Popen(
        [exe, "authorize", "drive"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="ignore",
        creationflags=_CREATE_NO_WINDOW,
    )

    out_chunks: list[str] = []
    err_chunks: list[str] = []

    def _leer_stream(stream, destino):
        try:
            for linea in stream:
                destino.append(linea)
        except Exception:
            pass

    t_out = threading.Thread(target=_leer_stream, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_leer_stream, args=(proc.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()

    inicio = time.monotonic()
    while proc.poll() is None:
        if cancel_event and cancel_event.is_set():
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise RuntimeError("Conexión cancelada.")
        if time.monotonic() - inicio >= timeout_seg:
            proc.terminate()
            raise RuntimeError(
                "Se agotó el tiempo de espera para iniciar sesión en el navegador. Intenta de nuevo."
            )
        time.sleep(0.2)

    t_out.join(timeout=2)
    t_err.join(timeout=2)

    salida = "".join(out_chunks) + "\n" + "".join(err_chunks)
    token_dict = _extraer_token_authorize(salida)
    if not token_dict:
        logger.warning("rclone authorize no devolvió token válido (rc=%s)", proc.returncode)
        raise RuntimeError(
            "No se completó la autorización con Google. Asegúrate de tocar 'Permitir' en el navegador."
        )

    email, nombre = _obtener_email_desde_token(str(token_dict["access_token"]))
    if not email:
        email = f"cuenta_{int(time.time())}"
    remote_id = _sanitizar_remote_id(email)
    token_json = json.dumps(token_dict, separators=(",", ":"))

    res = subprocess.run(
        [
            exe,
            "config",
            "create",
            remote_id,
            "drive",
            f"token={token_json}",
            "scope=drive",
            "--non-interactive",
            "--config",
            RCLONE_CONF_FILE,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=20,
        creationflags=_CREATE_NO_WINDOW,
    )
    if res.returncode != 0:
        logger.warning("Error guardando remote en rclone: %s", res.stderr.strip())
        raise RuntimeError("No se pudo guardar la conexión de la cuenta en la app.")

    _guardar_cuenta_nube_config(remote_id, email, nombre)
    return CuentaDrive(
        email=email,
        disco="",
        ruta="",
        etiqueta="Directo a la nube",
        tipo="rclone",
        remote_id=remote_id,
    )


def eliminar_cuenta_rclone(remote_id: str) -> bool:
    """Elimina una cuenta directa a la nube de rclone_cuentas.conf y config_cuenta.json."""
    exe = localizar_rclone()
    if exe and os.path.exists(RCLONE_CONF_FILE):
        try:
            subprocess.run(
                [exe, "config", "delete", remote_id, "--config", RCLONE_CONF_FILE],
                capture_output=True,
                timeout=10,
                creationflags=_CREATE_NO_WINDOW,
            )
        except Exception as exc:
            logger.warning("Error borrando remote %s: %s", remote_id, exc)

    cfg = cargar_config()
    cfg["cuentas_nube"] = [
        item
        for item in cfg.get("cuentas_nube", [])
        if isinstance(item, dict) and item.get("remote_id") != remote_id
    ]
    destinos = cfg.get("carpetas_destino_drive", {})
    if isinstance(destinos, dict):
        destinos.pop(f"rclone:{remote_id}", None)
        cfg["carpetas_destino_drive"] = destinos
    guardar_config(cfg)
    return True


def obtener_cuota_rclone(remote_id: str) -> CuotaDrive | None:
    """Consulta el espacio usado y total de una cuenta de Google Drive en la nube."""
    exe = localizar_rclone()
    if not exe or not remote_id or not os.path.exists(RCLONE_CONF_FILE):
        return None
    try:
        res = subprocess.run(
            [exe, "about", f"{remote_id}:", "--json", "--config", RCLONE_CONF_FILE],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=15,
            creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode != 0:
            return None
        data = json.loads(res.stdout)
        return CuotaDrive(
            usado_bytes=int(data.get("used", 0) or 0),
            total_bytes=int(data.get("total", 0) or 0),
            libre_bytes=int(data.get("free", 0) or 0),
        )
    except Exception as exc:
        logger.debug("No se pudo obtener cuota de %s: %s", remote_id, exc)
        return None


def listar_carpetas_drive(remote_id: str, subruta: str = "") -> list[str]:
    """Devuelve los nombres de las subcarpetas dentro de <remote_id>:<subruta>."""
    exe = localizar_rclone()
    if not exe or not remote_id or not os.path.exists(RCLONE_CONF_FILE):
        return []
    ruta_limpia = (subruta or "").strip("/\\").replace("\\", "/")
    objetivo = f"{remote_id}:{ruta_limpia}" if ruta_limpia else f"{remote_id}:"
    try:
        res = subprocess.run(
            [
                exe,
                "lsjson",
                objetivo,
                "--dirs-only",
                "--no-modtime",
                "--no-mimetype",
                "--config",
                RCLONE_CONF_FILE,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=25,
            creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode != 0:
            logger.warning("lsjson falló (%s): %s", objetivo, res.stderr.strip())
            return []
        items = json.loads(res.stdout)
        nombres = [
            str(it.get("Name", "")).strip()
            for it in items
            if isinstance(it, dict) and it.get("IsDir") and it.get("Name")
        ]
        nombres.sort(key=lambda s: s.lower())
        return nombres
    except Exception as exc:
        logger.warning("Error listando carpetas de %s: %s", objetivo, exc)
        return []


def crear_carpeta_drive(remote_id: str, subruta: str, nombre: str) -> bool:
    """Crea una nueva carpeta dentro de <remote_id>:<subruta>."""
    exe = localizar_rclone()
    nombre_limpio = (nombre or "").strip()
    if (
        not exe
        or not remote_id
        or not nombre_limpio
        or "/" in nombre_limpio
        or "\\" in nombre_limpio
        or not os.path.exists(RCLONE_CONF_FILE)
    ):
        return False

    base = (subruta or "").strip("/\\").replace("\\", "/")
    nueva = f"{base}/{nombre_limpio}" if base else nombre_limpio
    try:
        res = subprocess.run(
            [exe, "mkdir", f"{remote_id}:{nueva}", "--config", RCLONE_CONF_FILE],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=20,
            creationflags=_CREATE_NO_WINDOW,
        )
        return res.returncode == 0
    except Exception as exc:
        logger.warning("Error creando carpeta %s: %s", nueva, exc)
        return False


def subir_elementos_rclone(
    rutas_origen: list[str],
    remote_id: str,
    subruta_destino: str = "",
    saltar_existentes: bool = True,
    cancel_event: threading.Event | None = None,
    callback_progreso: Callable[[ProgresoTransferencia], None] | None = None,
) -> ResultadoSubida:
    """
    Sube archivos y carpetas DIRECTAMENTE a drive.google.com usando rclone.
    Usa 0 GB de caché en el disco C:.
    """
    t_inicio = time.monotonic()
    exe = localizar_rclone()
    base_dest = (subruta_destino or "").strip("/\\").replace("\\", "/")
    etiqueta_dest = f"Mi unidad / {base_dest}" if base_dest else "Mi unidad"

    if not exe or not os.path.exists(RCLONE_CONF_FILE):
        raise RuntimeError("La cuenta de nube no está configurada o falta rclone.exe.")

    errores: list[ErrorArchivo] = []
    trabajos: list[tuple[str, str, int, int]] = []  # (src, remote_dst, archivos, bytes)

    for origen in rutas_origen:
        orig_abs = os.path.abspath(origen)
        if not os.path.exists(orig_abs):
            errores.append(ErrorArchivo(orig_abs, "El archivo o carpeta ya no existe."))
            continue
        n_arch, n_bytes = calcular_resumen_ruta(orig_abs)
        if os.path.isdir(orig_abs):
            nombre_dir = os.path.basename(orig_abs.rstrip("\\/")) or "Carpeta"
            rel_dst = f"{base_dest}/{nombre_dir}" if base_dest else nombre_dir
            trabajos.append((orig_abs, f"{remote_id}:{rel_dst}", n_arch, n_bytes))
        else:
            rel_dst = base_dest
            objetivo = f"{remote_id}:{rel_dst}" if rel_dst else f"{remote_id}:"
            trabajos.append((orig_abs, objetivo, n_arch, n_bytes))

    total_archivos = sum(t[2] for t in trabajos)
    total_bytes = sum(t[3] for t in trabajos)

    if total_archivos == 0 or (cancel_event and cancel_event.is_set()):
        return ResultadoSubida(
            completados=0,
            omitidos=0,
            total_archivos=total_archivos,
            bytes_transferidos=0,
            duracion_seg=max(0.01, time.monotonic() - t_inicio),
            carpeta_destino=etiqueta_dest,
            cancelado=bool(cancel_event and cancel_event.is_set()),
            errores=errores,
        )

    base_bytes = 0
    base_archivos = 0
    total_subidos = 0
    cancelado = False

    for src, remote_dst, job_archivos, job_bytes in trabajos:
        if cancel_event and cancel_event.is_set():
            cancelado = True
            break

        cmd = [
            exe,
            "copy",
            src,
            remote_dst,
            "--config",
            RCLONE_CONF_FILE,
            "--transfers",
            "8",
            "--checkers",
            "16",
            "--drive-chunk-size",
            "64M",
            "--fast-list",
            "--retries",
            "3",
            "--low-level-retries",
            "10",
            "--stats",
            "0.5s",
            "--stats-log-level",
            "NOTICE",
            "--use-json-log",
        ]
        if not saltar_existentes:
            cmd.append("--ignore-times")

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=_CREATE_NO_WINDOW,
        )

        watcher_stop = threading.Event()

        def _vigilar_cancelacion():
            while not watcher_stop.is_set() and proc.poll() is None:
                if cancel_event and cancel_event.is_set():
                    try:
                        proc.terminate()
                        proc.wait(timeout=2)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    return
                watcher_stop.wait(0.2)

        t_watch = threading.Thread(target=_vigilar_cancelacion, daemon=True)
        t_watch.start()

        job_bytes_vistos = 0
        job_transfers_vistos = 0
        job_errores = 0
        ultima_velocidad_mbs = 0.0

        try:
            assert proc.stderr is not None
            for linea in proc.stderr:
                if cancel_event and cancel_event.is_set():
                    cancelado = True
                obj = _parsear_linea_json_rclone(linea)
                if not obj:
                    continue

                nivel = str(obj.get("level", "")).lower()
                if nivel in ("error", "critical"):
                    job_errores += 1
                    nombre_err = str(obj.get("object") or os.path.basename(src))
                    msg_err = str(obj.get("msg") or "Error de subida")
                    errores.append(ErrorArchivo(nombre_err, msg_err))
                    continue

                stats = obj.get("stats")
                if isinstance(stats, dict):
                    st_bytes = int(stats.get("bytes", 0) or 0)
                    st_transfers = int(stats.get("transfers", 0) or 0)
                    st_speed = float(stats.get("speed", 0.0) or 0.0)
                    ultima_velocidad_mbs = max(0.0, st_speed / (1024 * 1024))

                    job_bytes_vistos = max(job_bytes_vistos, st_bytes)
                    job_transfers_vistos = max(job_transfers_vistos, st_transfers)

                    actual_total = min(total_bytes, base_bytes + job_bytes_vistos)
                    arch_total = min(total_archivos, base_archivos + job_transfers_vistos)

                    rem = max(0, total_bytes - actual_total)
                    if st_speed > 1024:
                        eta_seg = rem / st_speed
                    else:
                        eta_seg = float(stats.get("eta") or 0.0)

                    archivo_actual = os.path.basename(src)
                    transferring = stats.get("transferring")
                    if isinstance(transferring, list) and transferring:
                        primero = transferring[0]
                        if isinstance(primero, dict) and primero.get("name"):
                            archivo_actual = os.path.basename(str(primero["name"]))

                    if callback_progreso:
                        callback_progreso(
                            ProgresoTransferencia(
                                actual_bytes=actual_total,
                                total_bytes=total_bytes,
                                velocidad_mbs=ultima_velocidad_mbs,
                                eta_seg=eta_seg,
                                archivos_completados=arch_total,
                                total_archivos=total_archivos,
                                archivo_actual=archivo_actual,
                            )
                        )
        finally:
            watcher_stop.set()
            proc.wait()
            t_watch.join(timeout=1)

        if cancel_event and cancel_event.is_set():
            cancelado = True
            total_subidos += job_transfers_vistos
            base_bytes += job_bytes_vistos
            break

        if proc.returncode != 0 and job_errores == 0:
            errores.append(
                ErrorArchivo(
                    src,
                    "No se pudo completar la subida de este elemento. Revisa tu conexión e intenta nuevamente.",
                )
            )

        total_subidos += job_transfers_vistos
        base_bytes += job_bytes
        base_archivos += job_archivos

    duracion = max(0.01, time.monotonic() - t_inicio)
    omitidos = 0
    if not cancelado and len(errores) == 0:
        omitidos = max(0, total_archivos - total_subidos)

    if callback_progreso and not cancelado:
        callback_progreso(
            ProgresoTransferencia(
                actual_bytes=min(base_bytes, total_bytes),
                total_bytes=total_bytes,
                velocidad_mbs=0.0,
                eta_seg=0.0,
                archivos_completados=min(base_archivos, total_archivos),
                total_archivos=total_archivos,
                archivo_actual="",
            )
        )

    return ResultadoSubida(
        completados=total_subidos,
        omitidos=omitidos,
        total_archivos=total_archivos,
        bytes_transferidos=min(base_bytes, total_bytes),
        duracion_seg=duracion,
        carpeta_destino=etiqueta_dest,
        cancelado=cancelado,
        errores=errores,
    )
