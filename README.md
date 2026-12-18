# DriveFlow

<p align="center">
  <strong>Cliente de escritorio de alto rendimiento y arquitectura híbrida para Google Drive en Windows.</strong><br/>
  Combina transferencia directa <em>Zero-Cache</em> (vía <code>rclone</code>), sincronización local paralela con telemetría SQLite de DriveFS y descarga multi-stream HTTP <code>Range</code> bajo una interfaz accesible de 3 pasos.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+"/>
  <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?logo=windows&logoColor=white" alt="Windows 10/11"/>
  <img src="https://img.shields.io/badge/UI-CustomTkinter-2EA043" alt="CustomTkinter"/>
  <img src="https://img.shields.io/badge/Engine-Rclone%20%2B%20Multi--Thread%20IO-1F6FEB" alt="Dual Engine"/>
  <img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="MIT License"/>
</p>

---

## El Problema y la Solución de Ingeniería

Al transferir colecciones grandes (10+ GB o cientos de archivos) mediante **Google Drive para escritorio (`G:\`)**, aparecen tres limitaciones reales:

1. **Cuello de botella de almacenamiento (`ENOSPC` / `[Errno 28]`):** DriveFS duplica temporalmente los archivos en la caché de `C:\` antes de subirlos a la nube, agotando discos SSD pequeños.
2. **Estado de sincronización opaco:** Windows muestra la copia a `G:\` como terminada, aunque DriveFS siga subiendo archivos en segundo plano durante minutos u horas.
3. **Falta de herramientas simples para usuarios no técnicos:** Los clientes CLI/GUI avanzados exponen *remotes*, *flags* y terminales difíciles de usar para personas sin experiencia técnica.

**DriveFlow** resuelve los tres problemas con una **arquitectura desacoplada de doble motor**:

- **Modo Directo a la Nube (`rclone`, Zero-Cache):** Transmite directo a `drive.google.com` usando **0 GB de caché en `C:\`**, 8 transferencias paralelas, 16 *checkers*, bloques de 64 MB, explorador visual de carpetas y consulta de cuota en vivo.
- **Modo Disco Local (`G:\`, DriveFS):** Copia paralela tolerante a fallos con búferes reutilizables *thread-local*, monitoreo en tiempo real sobre las bases SQLite de Google Drive para escritorio y **limpiador seguro de caché en 1 clic**.
- **Descargador Multi-Stream (sin API):** Descarga enlaces públicos de Drive con hasta 8 conexiones HTTP `Range` simultáneas, escritura atómica `.part`, validación anti-HTML y exportación automática de Google Docs/Sheets/Slides.

---

## Arquitectura del Sistema

```mermaid
flowchart TD
    subgraph UI["Capa de Presentación (Windows Desktop)"]
        APP["ui.py (CustomTkinter Dark/Light)"]
        DND["win_dnd.py (Win32 WM_DROPFILES 64-bit)"]
        DND -->|"Rutas Unicode"| APP
    end

    subgraph CORE["Capa de Orquestación y Transferencia"]
        RC["rclone_engine.py (Direct Cloud Zero-Cache)"]
        TR["transfer.py (Parallel Local IO + HTTP Range)"]
        MOD["models.py (Dataclasses tipadas)"]
    end

    subgraph SYS["Capa de Cuentas, Telemetría y Mantenimiento"]
        ACC["accounts.py (DriveFS Discovery + Sync Monitor)"]
        CACHE["Cache Cleaner Seguro (content_cache / thumbnails)"]
    end

    subgraph PERS["Persistencia y Observabilidad"]
        CFG["config.py (Escritura atómica JSON)"]
        LOG["drive_app.log (RotatingFileHandler)"]
    end

    APP --> RC
    APP --> TR
    APP --> ACC
    APP --> CACHE
    APP --> CFG
    RC -->|"JSON log stream (stderr)"| APP
    TR -->|"Callbacks throttled thread-safe"| APP
    ACC -->|"SQLite RO WAL + Protobuf parser"| GDFS[("Google DriveFS Local DB")]
    RC -->|"HTTPS API / OAuth2"| CLOUD[("Google Drive Cloud")]
    TR -->|"HTTP Range 8-Stream"| CLOUD
    TR -->|"Zero-copy thread-local 4 MB"| GDRIVE[("Unidad Virtual G:\\")]
    CORE --> LOG
    ACC --> LOG
```

---

## Comparativa de Motores

| Característica | ☁️ Directo a la Nube (`rclone`) | 💻 Disco Local (`G:\` DriveFS) | ⬇️ Descargador Multi-Stream |
| :--- | :---: | :---: | :---: |
| **Uso de caché en `C:\`** | **0 GB** | Temporal (configurable) | Solo archivo destino (`.part`) |
| **Concurrencia** | 8 uploads / 16 checkers | 6 hilos (`ThreadPoolExecutor`) | Hasta 8 rangos HTTP paralelos |
| **Tamaño de búfer / chunk** | 64 MB por chunk | 4 MB reutilizable por hilo (`memoryview`) | 1 MB por stream |
| **Confirmación real en nube** | Al llegar a 100% | Telemetría SQLite en tiempo real | Verificación + `os.replace` atómico |
| **Tolerancia a fallos** | `--retries 3`, `--low-level-retries 10` | 3 reintentos por archivo, sin abortar el lote | Reanudación por byte exacto en rango |
| **Rutas largas (>260 chars)** | Nativo | Prefijo `\\?\` automático | Prefijo `\\?\` automático |

---

## Decisiones Técnicas Destacadas

- **Drag & Drop nativo de Windows sin dependencias externas (`win_dnd.py`):** Subclassing de `WndProc` mediante `ctypes` con tipos explícitos de 64 bits (`c_ssize_t`, `c_size_t`), `GetAncestor(GA_ROOT)`, `ChangeWindowMessageFilterEx` y restauración segura en `WM_DESTROY`.
- **Parser Protobuf minimalista para cuentas DriveFS (`accounts.py`):** Lee la propiedad `driveway_account` en `metadata_sqlite_db` decodificando campos *wire-type 2* con longitud *varint*, evitando falsos positivos o caracteres residuales y soportando dominios corporativos/educativos además de `@gmail.com`.
- **Telemetría SQLite en vivo sin bloqueos:** Abre `metadata_sqlite_db` y `mirror_sqlite.db` en modo solo lectura (`mode=ro`, *WAL-aware*, timeout `0.4 s`) consultando exclusivamente colas reales pendientes (`operations`, `items` sin cloud ID, `pending_uploads`, `queued_uploads`).
- **IO eficiente y deduplicación segura (`transfer.py`):** Búferes `bytearray` + `memoryview` almacenados en `threading.local()` (~24 MB RAM total en 6 hilos). La deduplicación compara **tamaño + `mtime` (`<= 2 s`)**, evitando omitir archivos modificados que conservan el mismo peso en bytes.
- **UI 100% *thread-safe* y libre de bloqueos:** Toda actualización desde hilos de trabajo usa `self.after(0, handler, *args)` con valores inmutables (eliminando condiciones de carrera y `NameError` sobre excepciones en closures).
- **Persistencia atómica y observabilidad sin consola:** Ejecución bajo `pythonw.exe` (sin ventana CMD), configuración escrita vía archivo `.tmp` + `os.replace`, y rotación de logs (`1 MB × 2 backups`).
- **Diseño resiliente para pantallas compactas:** Layout empacado de abajo hacia arriba (`side="bottom"` prioritario) garantizando que botones de acción, barra de progreso y métricas permanezcan visibles desde `640×620`.

---

## Estructura del Proyecto

```text
driveflow/
├── iniciar_app.bat          # Lanzador sin consola negra (pythonw / pyw)
├── instalar.bat             # Instalador en 1 clic de dependencias en Windows
├── app_desktop.py           # Entry point, inicialización de logger y excepthook
├── requirements.txt         # Dependencias (customtkinter, requests)
├── LICENSE                  # Licencia MIT
├── .gitignore               # Exclusión estricta de sesiones, logs y credenciales
└── drive_app/
    ├── __init__.py          # Metadatos y versión del paquete
    ├── models.py            # Dataclasses tipadas (cuentas, progreso, cuota, caché)
    ├── config.py            # Configuración atómica JSON y RotatingFileHandler
    ├── accounts.py          # Detección DriveFS, monitor SQLite y limpiador de caché
    ├── rclone_engine.py     # Motor directo a la nube, OAuth aislado y browser de carpetas
    ├── transfer.py          # Motor local paralelo y descargador HTTP Range multi-stream
    ├── win_dnd.py           # Integración nativa Win32 WM_DROPFILES (64-bit safe)
    └── ui.py                # Interfaz CustomTkinter de 3 pasos (Dark / Light)
```

---

## Instalación y Uso Rápido

### Requisitos
- **Windows 10 / 11**
- **Python 3.10+** (marcando *Add Python to PATH* al instalar)
- *(Opcional)* **Rclone** para el modo **Directo a la nube (0 GB en `C:`)**

### Pasos
```bash
git clone https://github.com/lukgutierrez/driveflow.git
cd driveflow
```
1. Haz doble clic en **`instalar.bat`** (instala `customtkinter` y `requests`).
2. *(Opcional, recomendado)* Instala `rclone` en PowerShell para activar el modo sin caché:
   ```powershell
   winget install Rclone.Rclone
   ```
3. Haz doble clic en **`iniciar_app.bat`** para abrir **DriveFlow**.

> **Nota sobre OAuth en `rclone`:** El identificador compartido de `rclone` puede alcanzar ocasionalmente el límite global de Google (`Error 403: rate_limit_exceeded`). En ese caso basta reintentar más tarde, usar el modo local `G:\` o configurar un `Client ID` propio de Google Cloud.

---

## Seguridad y Privacidad

- Ninguna credencial, token OAuth, correo ni log se incluye en el repositorio (`.gitignore` excluye `config_cuenta.json`, `rclone_cuentas.conf`, `drive_app.log*`, `*credentials*.json`, `*client_secret*.json` y `*token*.json`).
- Los tokens del modo directo se almacenan de forma **aislada** en `rclone_cuentas.conf` dentro de la carpeta local, sin alterar configuraciones globales del sistema.
- Las consultas a bases SQLite de Google DriveFS se realizan estrictamente en **modo solo lectura (`mode=ro`)**.
- El limpiador de caché **bloquea la eliminación** si detecta operaciones pendientes de sincronización.

---

## Roadmap

- [ ] Asistente en UI para cargar un `credentials.json` propio de Google Cloud y evitar límites OAuth compartidos.
- [ ] Empaquetado portable `.exe` (PyInstaller) con `rclone.exe` opcional integrado.
- [ ] Historial reciente de transferencias y cola persistente entre reinicios.
- [ ] Pruebas automatizadas en CI (`pytest` + `ruff`).

---

## Autor y Licencia

Desarrollado por **Luciano Gutiérrez** ([@lukgutierrez](https://github.com/lukgutierrez)).
Distribuido bajo la licencia [MIT](LICENSE).
