import glob
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import time
import urllib.parse

from .config import cargar_config, guardar_config
from .models import CuentaDrive, EstadoNube, InfoCacheDriveFS

logger = logging.getLogger("drive_app.accounts")

_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
_SUBCARPETAS_DRIVE = ("My Drive", "Mi unidad")


def _version_tuple(path: str) -> tuple[int, ...]:
    carpeta = os.path.basename(os.path.dirname(path))
    partes = re.findall(r"\d+", carpeta)
    return tuple(int(p) for p in partes) if partes else (0,)


def obtener_ejecutable_drivefs() -> str:
    """Encuentra dinámicamente el ejecutable más reciente de Google Drive para PC."""
    patrones = [
        r"C:\Program Files\Google\Drive File Stream\*\GoogleDriveFS.exe",
        r"C:\Program Files (x86)\Google\Drive File Stream\*\GoogleDriveFS.exe",
    ]
    candidatos: list[str] = []
    for patron in patrones:
        candidatos.extend(glob.glob(patron))

    if candidatos:
        candidatos.sort(key=_version_tuple, reverse=True)
        return candidatos[0]

    for launch_bat in (
        r"C:\Program Files\Google\Drive File Stream\launch.bat",
        r"C:\Program Files (x86)\Google\Drive File Stream\launch.bat",
    ):
        if os.path.exists(launch_bat):
            return launch_bat

    return ""


def lanzar_google_drive_ui() -> bool:
    """Abre la aplicación oficial de Google Drive para escritorio."""
    for lnk in (
        r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs\Google Drive.lnk",
        os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs\Google Drive.lnk"),
    ):
        if os.path.exists(lnk):
            try:
                os.startfile(lnk)
                return True
            except OSError as exc:
                logger.warning("No se pudo abrir acceso directo de Drive (%s): %s", lnk, exc)

    exe = obtener_ejecutable_drivefs()
    if exe:
        try:
            os.startfile(exe)
            return True
        except OSError as exc:
            logger.warning("No se pudo abrir DriveFS (%s): %s", exe, exc)
    return False


def _extraer_strings_protobuf(data: bytes) -> list[str]:
    """Decodifica campos string (wire type 2) de un protobuf sin librerías externas."""
    strings: list[str] = []
    i = 0
    n = len(data)
    while i < n:
        tag = data[i]
        wire = tag & 0x07
        i += 1
        if wire == 0:  # varint
            while i < n and (data[i] & 0x80):
                i += 1
            i += 1
        elif wire == 1:  # 64-bit
            i += 8
        elif wire == 2:  # length-delimited
            length = 0
            shift = 0
            while i < n:
                b = data[i]
                i += 1
                length |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            if length < 0 or i + length > n:
                break
            chunk = data[i : i + length]
            i += length
            try:
                texto = chunk.decode("utf-8")
                if texto and all(ord(c) >= 32 for c in texto):
                    strings.append(texto)
            except UnicodeDecodeError:
                pass
            if len(chunk) > 2:
                strings.extend(_extraer_strings_protobuf(chunk))
        elif wire == 5:  # 32-bit
            i += 4
        else:
            break
    return strings


def _leer_email_desde_metadata(token_dir: str) -> str | None:
    """Lee el correo de la cuenta directamente desde la propiedad 'driveway_account'."""
    for db_name in ("metadata_sqlite_db", "mirror_metadata_sqlite.db"):
        db_path = os.path.join(token_dir, db_name)
        if not os.path.exists(db_path):
            continue

        encoded_path = urllib.parse.quote(db_path.replace("\\", "/"), safe=":/")
        for uri in (
            f"file:{encoded_path}?mode=ro&immutable=1",
            f"file:{encoded_path}?mode=ro",
        ):
            con = None
            try:
                con = sqlite3.connect(uri, uri=True, timeout=0.5)
                row = con.execute(
                    "SELECT value FROM properties WHERE property = 'driveway_account'"
                ).fetchone()
                if not row or not row[0]:
                    continue

                raw_val = row[0]
                if isinstance(raw_val, (bytes, bytearray)):
                    for texto in _extraer_strings_protobuf(bytes(raw_val)):
                        if _EMAIL_RE.fullmatch(texto.strip()):
                            return texto.strip().lower()
                    texto_fallback = bytes(raw_val).decode("utf-8", errors="ignore")
                    matches = _EMAIL_RE.findall(texto_fallback)
                    if matches:
                        return matches[0].lower()
                elif isinstance(raw_val, str):
                    matches = _EMAIL_RE.findall(raw_val)
                    if matches:
                        return matches[0].lower()
            except sqlite3.Error as exc:
                logger.debug("No se pudo leer %s (%s): %s", db_name, uri, exc)
            finally:
                if con is not None:
                    con.close()
    return None


def _mapear_tokens_a_discos(drivefs_dir: str) -> dict[str, str]:
    """Lee logs recientes de DriveFS y retorna {token: 'G:'}."""
    logs = glob.glob(os.path.join(drivefs_dir, "Logs", "drive_fs*.txt"))
    logs.sort(key=lambda p: os.path.getmtime(p), reverse=True)

    token_mounts: dict[str, str] = {}
    for log_path in logs:
        try:
            with open(log_path, "r", encoding="utf-8", errors="ignore") as fp:
                cur_token = None
                for line in fp:
                    m_tok = re.search(r'Account persistable_token:\s*"(\d+)"', line)
                    if m_tok:
                        cur_token = m_tok.group(1)
                    m_mount = re.search(r"mounted at '([A-Z]:)'", line)
                    if m_mount and cur_token and cur_token not in token_mounts:
                        token_mounts[cur_token] = m_mount.group(1).upper()
        except OSError:
            continue
    return token_mounts


def obtener_token_dir_por_disco(disco: str) -> str | None:
    """Devuelve la carpeta %LOCALAPPDATA%\\Google\\DriveFS\\<token> asociada a un disco."""
    disco_norm = (disco or "").strip().upper()
    if len(disco_norm) == 1:
        disco_norm += ":"
    if len(disco_norm) < 2 or disco_norm[1] != ":":
        return None
    disco_norm = disco_norm[:2]

    drivefs_dir = os.path.expandvars(r"%LOCALAPPDATA%\Google\DriveFS")
    if not os.path.isdir(drivefs_dir):
        return None

    token_mounts = _mapear_tokens_a_discos(drivefs_dir)
    for token, mounted_drive in token_mounts.items():
        if mounted_drive == disco_norm:
            cand = os.path.join(drivefs_dir, token)
            if os.path.isdir(cand):
                return cand

    # Respaldo si los logs rotaron y hay exactamente una cuenta local
    if os.path.exists(f"{disco_norm}\\"):
        numeric_dirs = [
            os.path.join(drivefs_dir, name)
            for name in os.listdir(drivefs_dir)
            if name.isdigit() and os.path.isdir(os.path.join(drivefs_dir, name))
        ]
        if len(numeric_dirs) == 1:
            return numeric_dirs[0]

    return None


def consultar_estado_sincronizacion_nube(disco: str) -> EstadoNube:
    """
    Consulta en modo solo lectura las bases locales de DriveFS para estimar
    cuántos elementos siguen pendientes de subir a drive.google.com.
    """
    token_dir = obtener_token_dir_por_disco(disco)
    if not token_dir:
        return EstadoNube(disponible=False)

    meta_db = os.path.join(token_dir, "metadata_sqlite_db")
    if not os.path.exists(meta_db):
        return EstadoNube(disponible=False)

    ops = 0
    local_ids = 0
    sin_id = 0
    pending = 0
    queued = 0

    enc_meta = urllib.parse.quote(meta_db.replace("\\", "/"), safe=":/")
    con = None
    try:
        con = sqlite3.connect(f"file:{enc_meta}?mode=ro", uri=True, timeout=0.4)
        ops = int(con.execute("SELECT COUNT(*) FROM operations").fetchone()[0])
        local_ids = int(con.execute("SELECT COUNT(*) FROM local_stable_ids").fetchone()[0])
        sin_id = int(
            con.execute(
                "SELECT COUNT(*) FROM items "
                "WHERE (id IS NULL OR id = '') AND trashed = 0 AND is_tombstone = 0"
            ).fetchone()[0]
        )
    except sqlite3.OperationalError as exc:
        logger.debug("metadata_sqlite_db ocupada o no legible: %s", exc)
        return EstadoNube(disponible=False)
    except sqlite3.Error as exc:
        logger.debug("Error consultando metadata_sqlite_db: %s", exc)
        return EstadoNube(disponible=False)
    finally:
        if con is not None:
            con.close()

    mirror_db = os.path.join(token_dir, "mirror_sqlite.db")
    if os.path.exists(mirror_db):
        enc_mirror = urllib.parse.quote(mirror_db.replace("\\", "/"), safe=":/")
        con_m = None
        try:
            con_m = sqlite3.connect(f"file:{enc_mirror}?mode=ro", uri=True, timeout=0.4)
            pending = int(con_m.execute("SELECT COUNT(*) FROM pending_uploads").fetchone()[0])
            queued = int(con_m.execute("SELECT COUNT(*) FROM queued_uploads").fetchone()[0])
        except sqlite3.Error as exc:
            logger.debug("Error consultando mirror_sqlite.db: %s", exc)
        finally:
            if con_m is not None:
                con_m.close()

    pendientes = max(ops, local_ids, sin_id) + pending + queued
    return EstadoNube(
        disponible=True,
        pendientes=pendientes,
        sincronizado=(pendientes == 0),
    )


def mapear_discos_a_emails() -> dict[str, str]:
    """Asocia cada letra de disco de Google Drive (ej. 'G:') con su correo real."""
    drivefs_dir = os.path.expandvars(r"%LOCALAPPDATA%\Google\DriveFS")
    if not os.path.isdir(drivefs_dir):
        return {}

    logs = glob.glob(os.path.join(drivefs_dir, "Logs", "drive_fs*.txt"))
    logs.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    token_mounts = _mapear_tokens_a_discos(drivefs_dir)

    mapeo: dict[str, str] = {}
    for token, disco in token_mounts.items():
        token_dir = os.path.join(drivefs_dir, token)
        email = _leer_email_desde_metadata(token_dir) if os.path.isdir(token_dir) else None

        if not email:
            for log_path in logs:
                try:
                    with open(log_path, "r", encoding="utf-8", errors="ignore") as fp:
                        for line in fp:
                            if token in line:
                                matches = _EMAIL_RE.findall(line)
                                if matches:
                                    email = matches[0].lower()
                                    break
                except OSError:
                    continue
                if email:
                    break

        mapeo[disco] = email or f"Cuenta {token[:6]}"

    return mapeo


def _discos_drivefs_preferencias() -> list[str]:
    """Consulta root_preference_sqlite.db para detectar letras montadas por DriveFS."""
    pref_db = os.path.expandvars(r"%LOCALAPPDATA%\Google\DriveFS\root_preference_sqlite.db")
    if not os.path.exists(pref_db):
        return []

    encoded = urllib.parse.quote(pref_db.replace("\\", "/"), safe=":/")
    con = None
    discos: list[str] = []
    try:
        con = sqlite3.connect(f"file:{encoded}?mode=ro&immutable=1", uri=True, timeout=0.5)
        rows = con.execute(
            "SELECT last_mount_point, name FROM media WHERE ignored = 0"
        ).fetchall()
        for mount_point, name in rows:
            if not mount_point:
                continue
            mp = str(mount_point).strip().upper()
            if (name and "google drive" in str(name).lower()) or mp.startswith(("G:", "H:", "I:")):
                if len(mp) >= 2 and mp[1] == ":":
                    discos.append(mp[0])
    except sqlite3.Error:
        return []
    finally:
        if con is not None:
            con.close()
    return discos


def _drivefs_esta_corriendo() -> bool:
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq GoogleDriveFS.exe", "/NH"],
            text=True,
            errors="ignore",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return "googledrivefs.exe" in out.lower()
    except Exception:
        return False


def obtener_info_cache_drivefs() -> InfoCacheDriveFS:
    """Calcula el tamaño de la caché local de Google Drive y verifica si es seguro limpiarla."""
    try:
        bytes_libres_c = shutil.disk_usage("C:\\").free
    except OSError:
        bytes_libres_c = 0

    drivefs_dir = os.path.expandvars(r"%LOCALAPPDATA%\Google\DriveFS")
    if not os.path.isdir(drivefs_dir):
        return InfoCacheDriveFS(existe=False, bytes_libres_c=bytes_libres_c)

    bytes_cache = 0
    archivos_cache = 0
    ops_total = 0
    sin_id_total = 0
    encontrado = False

    for entry in os.listdir(drivefs_dir):
        if not entry.isdigit():
            continue
        token_dir = os.path.join(drivefs_dir, entry)
        if not os.path.isdir(token_dir):
            continue
        encontrado = True

        for sub_cache in ("content_cache", "thumbnails_cache"):
            cache_path = os.path.join(token_dir, sub_cache)
            if not os.path.isdir(cache_path):
                continue
            for root, _, files in os.walk(cache_path):
                for fname in files:
                    fpath = os.path.join(root, fname)
                    try:
                        bytes_cache += os.path.getsize(fpath)
                        archivos_cache += 1
                    except OSError:
                        pass

        meta_db = os.path.join(token_dir, "metadata_sqlite_db")
        if os.path.exists(meta_db):
            enc_meta = urllib.parse.quote(meta_db.replace("\\", "/"), safe=":/")
            con = None
            try:
                con = sqlite3.connect(f"file:{enc_meta}?mode=ro", uri=True, timeout=0.5)
                ops_total += int(con.execute("SELECT COUNT(*) FROM operations").fetchone()[0])
                sin_id_total += int(
                    con.execute(
                        "SELECT COUNT(*) FROM items "
                        "WHERE (id IS NULL OR id = '') AND trashed = 0 AND is_tombstone = 0"
                    ).fetchone()[0]
                )
            except sqlite3.Error as exc:
                logger.debug("No se pudo leer operaciones en %s: %s", token_dir, exc)
            finally:
                if con is not None:
                    con.close()

    return InfoCacheDriveFS(
        existe=encontrado,
        bytes_cache=bytes_cache,
        archivos_cache=archivos_cache,
        ops_pendientes=ops_total,
        sin_id_nube=sin_id_total,
        bytes_libres_c=bytes_libres_c,
    )


def limpiar_cache_drivefs(forzar: bool = False) -> tuple[bool, int, str]:
    """
    Limpia de forma segura la caché temporal (content_cache y thumbnails_cache) de DriveFS.
    Por seguridad, no borra archivos si todavía hay subidas pendientes en cola.
    """
    info = obtener_info_cache_drivefs()
    if not info.existe:
        return (True, 0, "No se encontró caché local de Google Drive para escritorio.")

    if not forzar and not info.seguro_limpiar:
        pend = max(info.ops_pendientes, info.sin_id_nube)
        return (
            False,
            0,
            f"Todavía hay {pend} archivo(s) pendientes de subir a internet. "
            "Espera a que Google Drive termine para no perder ningún archivo.",
        )

    libre_antes = info.bytes_libres_c
    estaba_corriendo = _drivefs_esta_corriendo()

    if estaba_corriendo:
        exe = obtener_ejecutable_drivefs()
        if exe and exe.lower().endswith(".exe"):
            try:
                subprocess.run(
                    [exe, "--quit"],
                    timeout=5,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except Exception:
                pass
        for _ in range(8):
            if not _drivefs_esta_corriendo():
                break
            time.sleep(0.5)
        if _drivefs_esta_corriendo():
            subprocess.run(
                ["taskkill", "/F", "/IM", "GoogleDriveFS.exe"],
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            time.sleep(1.0)

    drivefs_dir = os.path.expandvars(r"%LOCALAPPDATA%\Google\DriveFS")
    bytes_borrados = 0
    errores_borrado = 0

    for entry in os.listdir(drivefs_dir):
        if not entry.isdigit():
            continue
        token_dir = os.path.join(drivefs_dir, entry)
        if not os.path.isdir(token_dir):
            continue
        for sub_cache in ("content_cache", "thumbnails_cache"):
            cache_path = os.path.join(token_dir, sub_cache)
            if not os.path.isdir(cache_path):
                continue
            for root, dirs, files in os.walk(cache_path, topdown=False):
                for fname in files:
                    fpath = os.path.join(root, fname)
                    try:
                        sz = os.path.getsize(fpath)
                        os.remove(fpath)
                        bytes_borrados += sz
                    except OSError:
                        errores_borrado += 1
                for dname in dirs:
                    dpath = os.path.join(root, dname)
                    try:
                        os.rmdir(dpath)
                    except OSError:
                        pass

    if estaba_corriendo:
        lanzar_google_drive_ui()

    try:
        libre_despues = shutil.disk_usage("C:\\").free
        liberado_real = max(bytes_borrados, max(0, libre_despues - libre_antes))
    except OSError:
        liberado_real = bytes_borrados

    gb = liberado_real / (1024 ** 3)
    if errores_borrado > 0 and liberado_real == 0:
        return (
            False,
            0,
            "Algunos archivos de caché estaban bloqueados. Intenta cerrar Google Drive e intentar otra vez.",
        )

    return (
        True,
        liberado_real,
        f"Se liberaron {gb:.2f} GB de caché en tu disco C:.",
    )


def detectar_cuentas_disponibles() -> list[CuentaDrive]:
    """Retorna primero cuentas directas en la nube (rclone) y luego discos locales (G:\\)."""
    cuentas: list[CuentaDrive] = []

    try:
        from .rclone_engine import listar_cuentas_rclone

        cuentas.extend(listar_cuentas_rclone())
    except Exception as exc:
        logger.warning("Error detectando cuentas de nube: %s", exc)

    mapeo = mapear_discos_a_emails()
    locales: list[CuentaDrive] = []
    letras_vistas: set[str] = set()

    candidatas = _discos_drivefs_preferencias() + [chr(c) for c in range(ord("D"), ord("Z") + 1)]
    for letra in candidatas:
        if letra in letras_vistas:
            continue
        letras_vistas.add(letra)

        raiz = f"{letra}:\\"
        if not os.path.exists(raiz):
            continue

        for sub in _SUBCARPETAS_DRIVE:
            ruta_sub = os.path.join(raiz, sub)
            if os.path.isdir(ruta_sub):
                disco = f"{letra}:"
                email = mapeo.get(disco, f"Google Drive ({disco})")
                locales.append(
                    CuentaDrive(
                        email=email,
                        disco=disco,
                        ruta=ruta_sub,
                        etiqueta=sub,
                        tipo="local",
                        remote_id="",
                    )
                )
                break

    locales.sort(key=lambda c: c.disco)
    cuentas.extend(locales)
    return cuentas


def forzar_cambio_cuenta_drive() -> bool:
    """
    Cierra DriveFS, limpia credenciales locales de DriveFS en Windows
    y abre nuevamente Google Drive para iniciar sesión con otra cuenta.
    """
    exe = obtener_ejecutable_drivefs()
    if exe and exe.lower().endswith(".exe"):
        try:
            subprocess.run(
                [exe, "--quit"],
                timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except Exception:
            pass

    subprocess.run(
        ["taskkill", "/F", "/IM", "GoogleDriveFS.exe"],
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    time.sleep(1.2)

    try:
        salida = subprocess.check_output(
            ["cmdkey", "/list"],
            text=True,
            errors="ignore",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        targets = re.findall(
            r"(?:Target|Destino):\s*(?:LegacyGeneric:target=)?(DriveFS_[0-9A-Za-z_]+)",
            salida,
        )
        for target in targets:
            subprocess.run(
                ["cmdkey", f"/delete:{target}"],
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            subprocess.run(
                ["cmdkey", f"/delete:LegacyGeneric:target={target}"],
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
    except Exception as exc:
        logger.warning("Error limpiando credenciales DriveFS: %s", exc)

    limpiar_cuenta_activa()
    return lanzar_google_drive_ui()


def cargar_cuenta_activa() -> CuentaDrive | None:
    """Carga la cuenta guardada en config_cuenta.json si sigue disponible."""
    cfg = cargar_config()
    raw = cfg.get("cuenta")
    if not isinstance(raw, dict):
        return None

    tipo = str(raw.get("tipo", "local")).strip() or "local"
    remote_id = str(raw.get("remote_id", "")).strip()

    if tipo == "rclone" and remote_id:
        try:
            from .rclone_engine import listar_cuentas_rclone

            for c in listar_cuentas_rclone():
                if c.remote_id == remote_id:
                    return c
        except Exception:
            pass
        return None

    ruta = raw.get("ruta", "")
    if not ruta or not os.path.isdir(ruta):
        return None

    norm_ruta = os.path.abspath(ruta)
    disco = norm_ruta[:2].upper() if len(norm_ruta) >= 2 and norm_ruta[1] == ":" else ""
    email = raw.get("email") or raw.get("nombre") or "Carpeta local de Drive"
    etiqueta = os.path.basename(norm_ruta.rstrip("\\/")) or disco

    return CuentaDrive(
        email=email,
        disco=disco,
        ruta=norm_ruta,
        etiqueta=etiqueta,
        tipo="local",
        remote_id="",
    )


def guardar_cuenta_activa(cuenta: CuentaDrive) -> CuentaDrive:
    """Persiste la cuenta elegida dentro de config_cuenta.json."""
    cfg = cargar_config()
    cfg["cuenta"] = {
        "nombre": cuenta.nombre_mostrar,
        "email": cuenta.email,
        "ruta": os.path.abspath(cuenta.ruta) if cuenta.ruta else "",
        "tipo": cuenta.tipo,
        "remote_id": cuenta.remote_id,
    }
    guardar_config(cfg)
    return cuenta


def limpiar_cuenta_activa() -> None:
    """Elimina únicamente la referencia de cuenta activa en la configuración."""
    cfg = cargar_config()
    cfg["cuenta"] = None
    guardar_config(cfg)
