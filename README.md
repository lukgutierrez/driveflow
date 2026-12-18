# Mi Google Drive Fácil

Aplicación de escritorio para Windows diseñada para que **cualquier persona** (sin conocimientos técnicos) pueda **subir archivos/carpetas a Google Drive** y **descargar enlaces públicos de Drive** en 3 pasos, sin ventanas negras ni comandos.

## Características

- **Interfaz ultra-simple de 3 pasos** con tema **Claro / Oscuro**.
- **Arrastrar y soltar (Drag & Drop)** nativo de Windows, más botones grandes **`+ Elegir archivos`** y **`+ Elegir carpeta`**.
- **Resumen previo**: muestra cuántos archivos y cuánto peso total tiene cada carpeta antes de subir.
- **Dos modos de subida:**
  1. **☁️ Directo a la nube (`rclone`, 0 GB de caché en `C:`):** sube directo a `drive.google.com` en paralelo (8 envíos simultáneos, bloques de 64 MB), incluye explorador visual de carpetas y botón para crear carpetas nuevas.
  2. **💻 Disco local (`G:\`, Google Drive para escritorio):** copia en paralelo tolerando errores y rutas largas, omite archivos idénticos (tamaño + fecha), monitorea la sincronización real hacia `drive.google.com` y trae un **limpiador seguro de caché en 1 clic** para liberar espacio en `C:`.
- **Descarga acelerada por enlace:** hasta 8 conexiones paralelas, validación contra páginas HTML de error, exportación automática de Docs/Sheets/Slides y archivo temporal `.part` para evitar descargas corruptas.
- **Recordatorio automático:** guarda tu cuenta activa, tu última carpeta destino en Drive y tu carpeta de descargas.

## Instalación rápida (Windows)

1. Descarga o clona este repositorio.
2. Haz doble clic en **`instalar.bat`** (una sola vez; instala `customtkinter` y `requests`).
3. Haz doble clic en **`iniciar_app.bat`** para abrir la aplicación.

> **Opcional (modo Directo a la nube sin llenar `C:`):** instala `rclone` ejecutando en PowerShell:
> ```powershell
> winget install Rclone.Rclone
> ```
> Luego pulsa **`☁️ Subida directa (0 GB en C:)`** dentro de la app.

## Estructura del proyecto

- `iniciar_app.bat` — Abre la aplicación sin consola negra (`pythonw`).
- `instalar.bat` — Instalador de dependencias en 1 clic.
- `app_desktop.py` — Punto de entrada y registro de errores (`drive_app.log`).
- `requirements.txt` — Dependencias de Python.
- `drive_app/`
  - `models.py` — Modelos de datos tipados.
  - `config.py` — Configuración local atómica y logger rotativo.
  - `rclone_engine.py` — Motor paralelo directo a la nube (`rclone`), explorador de carpetas y cuota.
  - `accounts.py` — Cuentas unificadas (nube + local), monitor de sincronización DriveFS y limpiador seguro de caché.
  - `transfer.py` — Motor local paralelo y descargador multi-stream seguro (`.part`).
  - `win_dnd.py` — Soporte nativo de arrastrar y soltar en Windows (64-bit safe).
  - `ui.py` — Interfaz gráfica en CustomTkinter.

## Privacidad

Los archivos personales (`config_cuenta.json`, `rclone_cuentas.conf`, `drive_app.log` y credenciales) están ignorados por `.gitignore` y nunca se suben al repositorio.

## Licencia

MIT License — © 2026 LukGutierrez
