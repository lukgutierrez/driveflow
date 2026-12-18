from dataclasses import dataclass, field


@dataclass(slots=True)
class CuentaDrive:
    """Representa una cuenta de Google Drive (directa en la nube o disco local)."""

    email: str
    disco: str
    ruta: str
    etiqueta: str = ""
    tipo: str = "local"  # "rclone" (directo a la nube) o "local" (DriveFS G:\)
    remote_id: str = ""

    @property
    def es_nube(self) -> bool:
        return self.tipo == "rclone" and bool(self.remote_id)

    @property
    def clave_destino(self) -> str:
        if self.es_nube:
            return f"rclone:{self.remote_id}"
        return self.ruta

    @property
    def nombre_mostrar(self) -> str:
        if self.es_nube:
            return f"☁️ {self.email} (Directo a la nube)"
        if self.disco:
            return f"💻 {self.email} (Disco {self.disco} local)"
        if self.etiqueta:
            return f"💻 {self.email} ({self.etiqueta})"
        return self.email


@dataclass(slots=True)
class ProgresoTransferencia:
    """Instantánea del progreso de una subida o descarga."""

    actual_bytes: int
    total_bytes: int
    velocidad_mbs: float
    eta_seg: float
    archivos_completados: int = 0
    total_archivos: int = 0
    archivo_actual: str = ""


@dataclass(slots=True)
class ErrorArchivo:
    """Detalle legible de un archivo que no pudo procesarse."""

    ruta: str
    motivo: str


@dataclass(slots=True)
class ResultadoSubida:
    """Resultado final de una transferencia de subida hacia Google Drive."""

    completados: int
    omitidos: int
    total_archivos: int
    bytes_transferidos: int
    duracion_seg: float
    carpeta_destino: str
    cancelado: bool = False
    errores: list[ErrorArchivo] = field(default_factory=list)


@dataclass(slots=True)
class ResultadoDescarga:
    """Resultado final de una descarga desde enlace de Google Drive."""

    ok: bool
    ruta_archivo: str = ""
    bytes_descargados: int = 0
    duracion_seg: float = 0.0
    cancelado: bool = False
    error: str = ""


@dataclass(slots=True)
class EstadoNube:
    """Estado de sincronización de Google Drive para escritorio hacia la nube."""

    disponible: bool
    pendientes: int = 0
    sincronizado: bool = False


@dataclass(slots=True)
class CuotaDrive:
    """Espacio usado y disponible en la cuenta de Google Drive."""

    usado_bytes: int = 0
    total_bytes: int = 0
    libre_bytes: int = 0


@dataclass(slots=True)
class InfoCacheDriveFS:
    """Estado de la caché temporal local de Google Drive para escritorio."""

    existe: bool
    bytes_cache: int = 0
    archivos_cache: int = 0
    ops_pendientes: int = 0
    sin_id_nube: int = 0
    bytes_libres_c: int = 0

    @property
    def seguro_limpiar(self) -> bool:
        return self.ops_pendientes == 0 and self.sin_id_nube == 0
