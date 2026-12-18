import json
import logging
import os
from logging.handlers import RotatingFileHandler
from typing import Any

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_FILE = os.path.join(BASE_DIR, "config_cuenta.json")
RCLONE_CONF_FILE = os.path.join(BASE_DIR, "rclone_cuentas.conf")
LOG_FILE = os.path.join(BASE_DIR, "drive_app.log")


def _default_downloads_dir() -> str:
    return os.path.join(os.path.expanduser("~"), "Downloads")


def _default_config() -> dict[str, Any]:
    return {
        "cuenta": None,
        "cuentas_nube": [],
        "tema": "dark",
        "carpeta_descarga": _default_downloads_dir(),
        "saltar_existentes": True,
        "carpetas_destino_drive": {},
    }


def configurar_logging() -> logging.Logger:
    """Configura un log rotativo seguro incluso bajo pythonw.exe (sin consola)."""
    logger = logging.getLogger("drive_app")
    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)
    logger.propagate = False

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    try:
        handler = RotatingFileHandler(
            LOG_FILE,
            maxBytes=1_048_576,
            backupCount=2,
            encoding="utf-8",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    except OSError:
        logger.addHandler(logging.NullHandler())

    return logger


def cargar_config() -> dict[str, Any]:
    """Lee la configuración y migra de forma transparente el formato antiguo."""
    cfg = _default_config()
    if not os.path.exists(CONFIG_FILE):
        return cfg

    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return cfg

    if not isinstance(raw, dict):
        return cfg

    # Migración desde formato plano legado {"nombre": ..., "email": ..., "ruta": ...}
    if "ruta" in raw and "cuenta" not in raw:
        cfg["cuenta"] = {
            "nombre": str(raw.get("nombre", "")).strip(),
            "email": str(raw.get("email", "")).strip(),
            "ruta": str(raw.get("ruta", "")).strip(),
        }
        return cfg

    cuenta = raw.get("cuenta")
    if isinstance(cuenta, dict) and (cuenta.get("ruta") or cuenta.get("remote_id")):
        cfg["cuenta"] = {
            "nombre": str(cuenta.get("nombre", "")).strip(),
            "email": str(cuenta.get("email", "")).strip(),
            "ruta": str(cuenta.get("ruta", "")).strip(),
            "tipo": str(cuenta.get("tipo", "local")).strip() or "local",
            "remote_id": str(cuenta.get("remote_id", "")).strip(),
        }

    cuentas_nube = raw.get("cuentas_nube")
    if isinstance(cuentas_nube, list):
        validas: list[dict[str, str]] = []
        for item in cuentas_nube:
            if isinstance(item, dict) and item.get("remote_id") and item.get("email"):
                validas.append(
                    {
                        "remote_id": str(item["remote_id"]).strip(),
                        "email": str(item["email"]).strip(),
                        "nombre": str(item.get("nombre", "")).strip(),
                    }
                )
        cfg["cuentas_nube"] = validas

    tema = raw.get("tema")
    if tema in ("dark", "light"):
        cfg["tema"] = tema

    carpeta_descarga = raw.get("carpeta_descarga")
    if isinstance(carpeta_descarga, str) and carpeta_descarga.strip():
        cfg["carpeta_descarga"] = carpeta_descarga.strip()

    if isinstance(raw.get("saltar_existentes"), bool):
        cfg["saltar_existentes"] = raw["saltar_existentes"]

    carpetas_dest = raw.get("carpetas_destino_drive")
    if isinstance(carpetas_dest, dict):
        cfg["carpetas_destino_drive"] = {
            str(k): str(v)
            for k, v in carpetas_dest.items()
            if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip()
        }

    return cfg


def guardar_config(data: dict[str, Any]) -> dict[str, Any]:
    """Guarda la configuración de forma atómica evitando archivos corruptos."""
    cfg = _default_config()
    cfg.update(data)

    tmp_path = f"{CONFIG_FILE}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=4, ensure_ascii=False)
    os.replace(tmp_path, CONFIG_FILE)
    return cfg
