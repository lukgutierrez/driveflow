import logging
import os
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox

import customtkinter as ctk

from .accounts import (
    cargar_cuenta_activa,
    consultar_estado_sincronizacion_nube,
    detectar_cuentas_disponibles,
    forzar_cambio_cuenta_drive,
    guardar_cuenta_activa,
    lanzar_google_drive_ui,
    limpiar_cache_drivefs,
    obtener_info_cache_drivefs,
)
from .config import cargar_config, guardar_config
from .models import (
    CuentaDrive,
    CuotaDrive,
    ErrorArchivo,
    InfoCacheDriveFS,
    ProgresoTransferencia,
    ResultadoDescarga,
    ResultadoSubida,
)
from .rclone_engine import (
    conectar_cuenta_google_rclone,
    crear_carpeta_drive,
    eliminar_cuenta_rclone,
    listar_carpetas_drive,
    localizar_rclone,
    obtener_cuota_rclone,
    subir_elementos_rclone,
)
from .transfer import (
    calcular_resumen_ruta,
    descargar_desde_enlace,
    formatear_bytes,
    formatear_tiempo,
    subir_elementos,
)
from .win_dnd import habilitar_arrastrar_y_soltar

logger = logging.getLogger("drive_app.ui")

_TAB_SUBIR = "📤 Guardar en mi Drive"
_TAB_DESCARGAR = "📥 Descargar de un enlace"
_METRICAS_INICIO = "Avance: 0%  •  Velocidad: --  •  Tiempo restante: --"

# Paleta (modo claro, modo oscuro) para alto contraste y lectura cómoda
_BG_APP = ("#f4f6f8", "#0d1117")
_BG_CARD = ("#ffffff", "#161b22")
_BG_INNER = ("#f8fafc", "#0d1117")
_BG_DROP = ("#f0fdf4", "#0f1c15")
_BORDER = ("#d0d7de", "#30363d")
_BORDER_DROP = ("#86efac", "#238636")
_TEXT_MAIN = ("#1f2328", "#f0f6fc")
_TEXT_MUTED = ("#57606a", "#8b949e")
_ACCENT_GREEN = ("#1a7f37", "#238636")
_ACCENT_GREEN_HOVER = ("#116329", "#2ea043")
_ACCENT_BLUE = ("#0969da", "#1f6feb")
_ACCENT_BLUE_HOVER = ("#0550ae", "#388bfd")
_ACCENT_RED = ("#cf222e", "#da3633")
_ACCENT_RED_HOVER = ("#a40e26", "#f85149")
_ACCENT_AMBER = ("#9a6700", "#e3b341")
_BTN_NEUTRAL = ("#eaeef2", "#21262d")
_BTN_NEUTRAL_HOVER = ("#d0d7de", "#30363d")


class DriveApp(ctk.CTk):
    """Ventana principal de Mi Google Drive Fácil."""

    def __init__(self):
        super().__init__()

        self.cfg = cargar_config()
        self.tema_actual = self.cfg.get("tema", "dark")
        ctk.set_appearance_mode(self.tema_actual)
        ctk.set_default_color_theme("green")

        self.title("Mi Google Drive Fácil")
        self.configure(fg_color=_BG_APP)
        self._centrar_ventana(740, 650)
        self.minsize(640, 620)

        # Estado de la aplicación
        self.cuentas_disponibles: list[CuentaDrive] = []
        self.cuenta_activa: CuentaDrive | None = None
        self.carpeta_destino_drive: str = ""
        self.elementos_subida: list[str] = []
        self.resumen_elementos: dict[str, tuple[int, int]] = {}
        self._rutas_calculando: set[str] = set()
        self._mensaje_cola_vacia: str = "Todavía no elegiste ningún archivo ni carpeta."
        self.carpeta_descarga: str = self.cfg.get(
            "carpeta_descarga",
            os.path.join(os.path.expanduser("~"), "Downloads"),
        )
        self.saltar_var = tk.BooleanVar(
            value=bool(self.cfg.get("saltar_existentes", True))
        )

        self.transferencia_en_curso = False
        self.ultima_subida_fue_nube = False
        self.cancel_event: threading.Event | None = None
        self.oauth_cancel_event: threading.Event | None = None
        self.sync_monitor_stop: threading.Event | None = None
        self.ultima_carpeta_resultado: str = ""
        self.ultimos_errores: list[ErrorArchivo] = []

        self._construir_ui()
        self._cargar_cuentas_iniciales()
        self._cambiar_pestana(_TAB_SUBIR)

        # Activar arrastrar y soltar cuando la ventana ya tiene su HWND real
        self.after(150, self._activar_drag_and_drop)

    def _centrar_ventana(self, ancho: int, alto: int) -> None:
        self.update_idletasks()
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        x = max(0, (sw - ancho) // 2)
        y = max(0, (sh - alto) // 2 - 20)
        self.geometry(f"{ancho}x{alto}+{x}+{y}")

    def _activar_drag_and_drop(self) -> None:
        habilitar_arrastrar_y_soltar(self, self._al_soltar_elementos)

    # =================================================================
    # CONSTRUCCIÓN DE INTERFAZ
    # =================================================================

    def _construir_ui(self) -> None:
        # 1. Cabecera limpia
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=20, pady=(8, 2))

        titulo_box = ctk.CTkFrame(header, fg_color="transparent")
        titulo_box.pack(side="left", fill="x", expand=True)

        ctk.CTkLabel(
            titulo_box,
            text="Mi Google Drive",
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=_TEXT_MAIN,
            anchor="w",
        ).pack(anchor="w")

        self.lbl_subtitulo = ctk.CTkLabel(
            titulo_box,
            text="Guarda y descarga tus archivos fácilmente",
            font=ctk.CTkFont(size=13),
            text_color=_TEXT_MUTED,
            anchor="w",
        )
        self.lbl_subtitulo.pack(anchor="w")

        self.btn_tema = ctk.CTkButton(
            header,
            text=self._texto_boton_tema(),
            width=125,
            height=34,
            corner_radius=8,
            fg_color=_BTN_NEUTRAL,
            hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._alternar_tema,
        )
        self.btn_tema.pack(side="right", anchor="n", pady=4)

        self.btn_conectar_nube = ctk.CTkButton(
            header,
            text="☁️ Subida directa (0 GB en C:)",
            width=195,
            height=34,
            corner_radius=8,
            fg_color=_ACCENT_BLUE,
            hover_color=_ACCENT_BLUE_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._iniciar_conexion_google_nube,
        )

        # 2. Barra de Cuenta Activa (1 fila simple)
        self.cuenta_card = ctk.CTkFrame(
            self,
            corner_radius=12,
            fg_color=_BG_CARD,
            border_width=1,
            border_color=_BORDER,
        )
        self.cuenta_card.pack(fill="x", padx=20, pady=(2, 6))

        fila_cuenta = ctk.CTkFrame(self.cuenta_card, fg_color="transparent")
        fila_cuenta.pack(fill="x", padx=12, pady=6)

        self.lbl_punto_cuenta = ctk.CTkLabel(
            fila_cuenta,
            text="●",
            font=ctk.CTkFont(size=16),
            text_color=_ACCENT_AMBER,
            width=18,
        )
        self.lbl_punto_cuenta.pack(side="left", padx=(0, 8))

        ctk.CTkLabel(
            fila_cuenta,
            text="Cuenta:",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=_TEXT_MAIN,
        ).pack(side="left", padx=(0, 8))

        self.cuenta_menu_var = tk.StringVar(value="Buscando cuenta...")
        self.menu_cuentas = ctk.CTkOptionMenu(
            fila_cuenta,
            variable=self.cuenta_menu_var,
            values=["Buscando cuenta..."],
            height=34,
            corner_radius=8,
            fg_color=_BTN_NEUTRAL,
            button_color=_BTN_NEUTRAL_HOVER,
            button_hover_color=_BORDER,
            text_color=_TEXT_MAIN,
            dropdown_fg_color=_BG_CARD,
            dropdown_text_color=_TEXT_MAIN,
            font=ctk.CTkFont(size=13),
            command=self._al_seleccionar_cuenta_dropdown,
        )
        self.menu_cuentas.pack(side="left", fill="x", expand=True, padx=(0, 10))

        self.btn_abrir_drive = ctk.CTkButton(
            fila_cuenta,
            text="Abrir Drive",
            width=100,
            height=34,
            corner_radius=8,
            fg_color=_ACCENT_GREEN,
            hover_color=_ACCENT_GREEN_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._abrir_drive_actual,
        )
        self.btn_abrir_drive.pack(side="left", padx=(0, 6))

        self.btn_otra_cuenta = ctk.CTkButton(
            fila_cuenta,
            text="Otra cuenta",
            width=100,
            height=34,
            corner_radius=8,
            fg_color=_BTN_NEUTRAL,
            hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._abrir_modal_otra_cuenta,
        )
        self.btn_otra_cuenta.pack(side="left")

        # Barra de ayuda si no hay Drive conectado
        self.barra_sin_cuenta = ctk.CTkFrame(
            self.cuenta_card,
            corner_radius=8,
            fg_color=("#fff8c5", "#2d2208"),
        )
        ctk.CTkLabel(
            self.barra_sin_cuenta,
            text="Conecta tu Google Drive para empezar a guardar archivos.",
            font=ctk.CTkFont(size=12),
            text_color=_TEXT_MAIN,
        ).pack(side="left", padx=12, pady=5)

        ctk.CTkButton(
            self.barra_sin_cuenta,
            text="Abrir Google Drive",
            width=136,
            height=26,
            corner_radius=6,
            fg_color=_ACCENT_BLUE,
            hover_color=_ACCENT_BLUE_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._iniciar_app_drive_y_refrescar,
        ).pack(side="right", padx=8, pady=4)

        # 3. Selector principal de modo (Subir / Descargar)
        self.selector_modo = ctk.CTkSegmentedButton(
            self,
            values=[_TAB_SUBIR, _TAB_DESCARGAR],
            height=36,
            corner_radius=10,
            font=ctk.CTkFont(size=14, weight="bold"),
            fg_color=_BG_CARD,
            selected_color=_ACCENT_GREEN,
            selected_hover_color=_ACCENT_GREEN_HOVER,
            unselected_color=_BG_CARD,
            unselected_hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            command=self._cambiar_pestana,
        )
        self.selector_modo.set(_TAB_SUBIR)
        self.selector_modo.pack(fill="x", padx=20, pady=(2, 6))

        # 4. Pie de progreso y resultado inline (se empaca ANTES del centro para que SIEMPRE sea visible)
        self.footer_card = ctk.CTkFrame(
            self,
            corner_radius=12,
            fg_color=_BG_CARD,
            border_width=1,
            border_color=_BORDER,
        )
        self.footer_card.pack(side="bottom", fill="x", padx=20, pady=(6, 12))

        fila_estado = ctk.CTkFrame(self.footer_card, fg_color="transparent")
        fila_estado.pack(fill="x", padx=14, pady=(8, 4))

        self.lbl_estado = ctk.CTkLabel(
            fila_estado,
            text="Listo para empezar.",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=_TEXT_MAIN,
            anchor="w",
        )
        self.lbl_estado.pack(side="left", fill="x", expand=True)

        self.btn_accion_footer = ctk.CTkButton(
            fila_estado,
            text="",
            width=106,
            height=28,
            corner_radius=7,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.btn_accion_footer_sec = ctk.CTkButton(
            fila_estado,
            text="",
            width=104,
            height=28,
            corner_radius=7,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        # Ocultos cuando está en reposo

        self.barra_progreso = ctk.CTkProgressBar(
            self.footer_card,
            height=12,
            corner_radius=6,
            progress_color=_ACCENT_GREEN,
            fg_color=_BTN_NEUTRAL,
        )
        self.barra_progreso.pack(fill="x", padx=14, pady=(0, 4))
        self.barra_progreso.set(0)

        self.lbl_metricas = ctk.CTkLabel(
            self.footer_card,
            text=_METRICAS_INICIO,
            font=ctk.CTkFont(size=12),
            text_color=_TEXT_MUTED,
            anchor="w",
        )
        self.lbl_metricas.pack(fill="x", padx=14, pady=(0, 8))

        # Contenedor central de contenido (ocupa el espacio restante)
        self.contenido_card = ctk.CTkFrame(
            self,
            corner_radius=12,
            fg_color=_BG_CARD,
            border_width=1,
            border_color=_BORDER,
        )
        self.contenido_card.pack(side="top", fill="both", expand=True, padx=20, pady=(0, 4))

        self.frame_subir = ctk.CTkFrame(self.contenido_card, fg_color="transparent")
        self.frame_descargar = ctk.CTkFrame(self.contenido_card, fg_color="transparent")

        self._construir_vista_subir()
        self._construir_vista_descargar()
        self._refrescar_lista_subida()

    # =================================================================
    # VISTA 1: GUARDAR EN MI DRIVE (3 PASOS CLAROS)
    # =================================================================

    def _construir_vista_subir(self) -> None:
        f = self.frame_subir

        # Se empacan primero los controles inferiores (abajo hacia arriba)
        # para que Paso 2 y Paso 3 NUNCA queden recortados en pantallas chicas.

        # Paso 3: Botón principal
        self.btn_subir = ctk.CTkButton(
            f,
            text="📤 Guardar en mi Drive",
            height=44,
            corner_radius=10,
            fg_color=_ACCENT_GREEN,
            hover_color=_ACCENT_GREEN_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=15, weight="bold"),
            command=self._iniciar_subida,
        )
        self.btn_subir.pack(side="bottom", fill="x", padx=16, pady=(4, 12))

        self.chk_saltar = ctk.CTkCheckBox(
            f,
            text="No volver a copiar archivos que ya están iguales",
            variable=self.saltar_var,
            font=ctk.CTkFont(size=12),
            text_color=_TEXT_MUTED,
            fg_color=_ACCENT_GREEN,
            hover_color=_ACCENT_GREEN_HOVER,
            command=self._guardar_preferencias,
        )
        self.chk_saltar.pack(side="bottom", anchor="w", padx=18, pady=(2, 4))

        destino_card = ctk.CTkFrame(
            f,
            corner_radius=10,
            fg_color=_BG_INNER,
            border_width=1,
            border_color=_BORDER,
        )
        destino_card.pack(side="bottom", fill="x", padx=16, pady=(0, 4))

        self.lbl_destino_drive = ctk.CTkLabel(
            destino_card,
            text="Mi unidad (carpeta principal)",
            font=ctk.CTkFont(size=13),
            text_color=_TEXT_MAIN,
            anchor="w",
        )
        self.lbl_destino_drive.pack(side="left", fill="x", expand=True, padx=12, pady=8)

        self.btn_destino_raiz = ctk.CTkButton(
            destino_card,
            text="Carpeta principal",
            width=118,
            height=28,
            corner_radius=6,
            fg_color=_BTN_NEUTRAL,
            hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            font=ctk.CTkFont(size=12),
            command=self._resetear_destino_drive,
        )

        self.btn_cambiar_destino_drive = ctk.CTkButton(
            destino_card,
            text="Cambiar carpeta",
            width=120,
            height=28,
            corner_radius=6,
            fg_color=_BTN_NEUTRAL,
            hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._elegir_destino_en_drive,
        )
        self.btn_cambiar_destino_drive.pack(side="right", padx=10, pady=6)

        # Paso 2
        ctk.CTkLabel(
            f,
            text="2. ¿Dónde guardarlo en tu Drive?",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=_TEXT_MAIN,
            anchor="w",
        ).pack(side="bottom", fill="x", padx=16, pady=(4, 4))

        # Paso 1 (botones prominentes arriba, zona de arrastre flexible abajo)
        ctk.CTkLabel(
            f,
            text="1. ¿Qué quieres guardar?",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=_TEXT_MAIN,
            anchor="w",
        ).pack(side="top", fill="x", padx=16, pady=(8, 4))

        botones_sel = ctk.CTkFrame(f, fg_color="transparent")
        botones_sel.pack(side="top", fill="x", padx=16, pady=(0, 6))

        self.btn_elegir_archivos = ctk.CTkButton(
            botones_sel,
            text="+ Elegir archivos",
            height=36,
            corner_radius=8,
            fg_color=_ACCENT_GREEN,
            hover_color=_ACCENT_GREEN_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._elegir_archivos,
        )
        self.btn_elegir_archivos.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.btn_elegir_carpeta = ctk.CTkButton(
            botones_sel,
            text="+ Elegir carpeta",
            height=36,
            corner_radius=8,
            fg_color=_BTN_NEUTRAL,
            hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._elegir_carpeta,
        )
        self.btn_elegir_carpeta.pack(side="left", fill="x", expand=True, padx=(6, 0))

        self.drop_card = ctk.CTkFrame(
            f,
            corner_radius=12,
            fg_color=_BG_DROP,
            border_width=2,
            border_color=_BORDER_DROP,
        )
        drop_card = self.drop_card
        drop_card.pack(side="top", fill="both", expand=True, padx=16, pady=(0, 4))

        self.drop_top_bar = ctk.CTkFrame(drop_card, fg_color="transparent")
        self.drop_top_bar.pack(side="top", fill="x", padx=12, pady=(8, 4))

        self.lbl_drop_titulo = ctk.CTkLabel(
            self.drop_top_bar,
            text="O arrastra archivos y carpetas aquí:",
            font=ctk.CTkFont(size=12),
            text_color=_TEXT_MAIN,
            anchor="w",
        )
        self.lbl_drop_titulo.pack(side="left", fill="x", expand=True)

        self.btn_limpiar_lista = ctk.CTkButton(
            self.drop_top_bar,
            text="Limpiar lista",
            width=96,
            height=26,
            corner_radius=6,
            fg_color=_BTN_NEUTRAL,
            hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            font=ctk.CTkFont(size=12),
            command=self._limpiar_cola_subida,
        )

        # Lista de elementos seleccionados (ocupa el resto y se encoge sin recortar botones)
        self.lista_subida_frame = ctk.CTkScrollableFrame(
            drop_card,
            fg_color="transparent",
            height=55,
        )
        self.lista_subida_frame.pack(side="top", fill="both", expand=True, padx=8, pady=(0, 4))

    # =================================================================
    # VISTA 2: DESCARGAR DE UN ENLACE (3 PASOS CLAROS)
    # =================================================================

    def _construir_vista_descargar(self) -> None:
        f = self.frame_descargar

        # Paso 1
        ctk.CTkLabel(
            f,
            text="1. Pega el enlace de Google Drive:",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=_TEXT_MAIN,
            anchor="w",
        ).pack(fill="x", padx=16, pady=(14, 6))

        link_row = ctk.CTkFrame(f, fg_color="transparent")
        link_row.pack(fill="x", padx=16, pady=(0, 4))

        self.entry_link = ctk.CTkEntry(
            link_row,
            placeholder_text="https://drive.google.com/file/d/.../view",
            height=38,
            corner_radius=8,
            fg_color=_BG_INNER,
            border_color=_BORDER,
            text_color=_TEXT_MAIN,
            font=ctk.CTkFont(size=13),
        )
        self.entry_link.pack(side="left", fill="x", expand=True, padx=(0, 8))

        ctk.CTkButton(
            link_row,
            text="Pegar",
            width=80,
            height=38,
            corner_radius=8,
            fg_color=_ACCENT_BLUE,
            hover_color=_ACCENT_BLUE_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._pegar_desde_portapapeles,
        ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            link_row,
            text="Borrar",
            width=74,
            height=38,
            corner_radius=8,
            fg_color=_BTN_NEUTRAL,
            hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            font=ctk.CTkFont(size=13),
            command=lambda: self.entry_link.delete(0, "end"),
        ).pack(side="left")

        ctk.CTkLabel(
            f,
            text="Funciona con archivos públicos o compartidos con 'Cualquier persona con el enlace'.",
            font=ctk.CTkFont(size=12),
            text_color=_TEXT_MUTED,
            anchor="w",
        ).pack(fill="x", padx=16, pady=(0, 12))

        # Paso 2
        ctk.CTkLabel(
            f,
            text="2. ¿Dónde guardarlo en tu computadora?",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=_TEXT_MAIN,
            anchor="w",
        ).pack(fill="x", padx=16, pady=(2, 6))

        dst_card = ctk.CTkFrame(
            f,
            corner_radius=10,
            fg_color=_BG_INNER,
            border_width=1,
            border_color=_BORDER,
        )
        dst_card.pack(fill="x", padx=16, pady=(0, 14))

        self.lbl_carpeta_descarga = ctk.CTkLabel(
            dst_card,
            text=self.carpeta_descarga,
            font=ctk.CTkFont(size=13),
            text_color=_TEXT_MAIN,
            anchor="w",
        )
        self.lbl_carpeta_descarga.pack(side="left", fill="x", expand=True, padx=12, pady=10)

        ctk.CTkButton(
            dst_card,
            text="Cambiar carpeta",
            width=120,
            height=30,
            corner_radius=6,
            fg_color=_BTN_NEUTRAL,
            hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._elegir_carpeta_descarga,
        ).pack(side="right", padx=10, pady=6)

        # Paso 3
        self.btn_descargar = ctk.CTkButton(
            f,
            text="📥 Descargar archivo",
            height=44,
            corner_radius=10,
            fg_color=_ACCENT_BLUE,
            hover_color=_ACCENT_BLUE_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=15, weight="bold"),
            command=self._iniciar_descarga,
        )
        self.btn_descargar.pack(side="bottom", fill="x", padx=16, pady=(4, 12))

    # =================================================================
    # TEMA Y PESTAÑAS
    # =================================================================

    def _texto_boton_tema(self) -> str:
        return "☀️ Modo claro" if self.tema_actual == "dark" else "🌙 Modo oscuro"

    def _alternar_tema(self) -> None:
        self.tema_actual = "light" if self.tema_actual == "dark" else "dark"
        ctk.set_appearance_mode(self.tema_actual)
        self.btn_tema.configure(text=self._texto_boton_tema())
        self._guardar_preferencias()

    def _cambiar_pestana(self, valor: str) -> None:
        if valor == _TAB_SUBIR:
            self.frame_descargar.pack_forget()
            self.frame_subir.pack(fill="both", expand=True)
            color_sel = _ACCENT_GREEN
            color_hov = _ACCENT_GREEN_HOVER
        else:
            self.frame_subir.pack_forget()
            self.frame_descargar.pack(fill="both", expand=True)
            color_sel = _ACCENT_BLUE
            color_hov = _ACCENT_BLUE_HOVER

        self.selector_modo.configure(
            selected_color=color_sel,
            selected_hover_color=color_hov,
        )

    def destroy(self) -> None:
        self._detener_monitoreo_nube()
        if self.oauth_cancel_event is not None:
            self.oauth_cancel_event.set()
        super().destroy()

    def _guardar_preferencias(self) -> None:
        cfg = cargar_config()
        cfg["tema"] = self.tema_actual
        cfg["carpeta_descarga"] = self.carpeta_descarga
        cfg["saltar_existentes"] = bool(self.saltar_var.get())
        destinos = dict(self.cfg.get("carpetas_destino_drive", {}))
        cfg["carpetas_destino_drive"] = destinos
        self.cfg = cfg
        guardar_config(cfg)

    # =================================================================
    # GESTIÓN DE CUENTAS
    # =================================================================

    def _cargar_cuentas_iniciales(self) -> None:
        self.cuentas_disponibles = detectar_cuentas_disponibles()
        guardada = cargar_cuenta_activa()

        elegida: CuentaDrive | None = None
        if guardada:
            for c in self.cuentas_disponibles:
                if guardada.es_nube and c.es_nube and c.remote_id == guardada.remote_id:
                    elegida = c
                    break
                if (
                    not guardada.es_nube
                    and not c.es_nube
                    and os.path.abspath(c.ruta).lower() == os.path.abspath(guardada.ruta).lower()
                ):
                    elegida = c
                    break
            if elegida is None and not guardada.es_nube and os.path.isdir(guardada.ruta):
                elegida = guardada
                self.cuentas_disponibles.append(elegida)
        elif self.cuentas_disponibles:
            elegida = self.cuentas_disponibles[0]
            guardar_cuenta_activa(elegida)

        self._aplicar_cuenta_activa(elegida)

    def _obtener_destino_guardado_cuenta(self, cuenta: CuentaDrive) -> str:
        destinos = self.cfg.get("carpetas_destino_drive", {})
        if cuenta.es_nube:
            return str(destinos.get(cuenta.clave_destino, "")).strip("/\\").replace("\\", "/")

        raiz = os.path.abspath(cuenta.ruta)
        guardado = destinos.get(raiz)
        if not guardado:
            return raiz
        guardado_abs = os.path.abspath(guardado)
        if not os.path.isdir(guardado_abs):
            return raiz
        try:
            if os.path.commonpath([raiz.lower(), guardado_abs.lower()]) == raiz.lower():
                return guardado_abs
        except ValueError:
            pass
        return raiz

    def _aplicar_cuenta_activa(self, cuenta: CuentaDrive | None) -> None:
        self._detener_monitoreo_nube()
        self.cuenta_activa = cuenta
        self.carpeta_destino_drive = (
            self._obtener_destino_guardado_cuenta(cuenta) if cuenta else ""
        )

        if self.cuentas_disponibles:
            nombres = [c.nombre_mostrar for c in self.cuentas_disponibles]
            self.menu_cuentas.configure(values=nombres, state="normal")
        else:
            self.menu_cuentas.configure(values=["Sin cuenta detectada"], state="disabled")

        tiene_nube = any(c.es_nube for c in self.cuentas_disponibles)
        self.barra_sin_cuenta.pack_forget()

        if not tiene_nube and localizar_rclone():
            self.btn_conectar_nube.pack(side="right", anchor="n", padx=(0, 8), pady=4)
        else:
            self.btn_conectar_nube.pack_forget()

        if cuenta and cuenta.es_nube:
            self.cuenta_menu_var.set(cuenta.nombre_mostrar)
            self.lbl_punto_cuenta.configure(text_color=_ACCENT_BLUE)
            self.btn_abrir_drive.configure(state="normal")
            self.lbl_subtitulo.configure(text="☁️ Conectado directo a la nube • No ocupa tu disco C:")
            self._refrescar_cuota_nube(cuenta.remote_id)
        elif cuenta and os.path.isdir(cuenta.ruta):
            self.cuenta_menu_var.set(cuenta.nombre_mostrar)
            self.lbl_punto_cuenta.configure(text_color=_ACCENT_GREEN)
            self.btn_abrir_drive.configure(state="normal")
            self.lbl_subtitulo.configure(text="Guarda y descarga tus archivos fácilmente")
        else:
            self.cuenta_menu_var.set("Sin cuenta detectada")
            self.lbl_punto_cuenta.configure(text_color=_ACCENT_AMBER)
            self.btn_abrir_drive.configure(state="disabled")
            self.lbl_subtitulo.configure(text="Guarda y descarga tus archivos fácilmente")
            self.barra_sin_cuenta.pack(fill="x", padx=10, pady=(0, 6))

        self._actualizar_texto_destino_drive()
        self._actualizar_estado_botones()

    def _refrescar_cuota_nube(self, remote_id: str) -> None:
        def _worker():
            cuota = obtener_cuota_rclone(remote_id)
            if cuota is not None:
                try:
                    self.after(0, self._al_recibir_cuota_nube, remote_id, cuota)
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    def _al_recibir_cuota_nube(self, remote_id: str, cuota: CuotaDrive) -> None:
        if not self.cuenta_activa or self.cuenta_activa.remote_id != remote_id:
            return
        if cuota.total_bytes > 0:
            texto = (
                f"☁️ Espacio en Google Drive: {formatear_bytes(cuota.usado_bytes)} usados "
                f"de {formatear_bytes(cuota.total_bytes)}  •  No ocupa tu disco C:"
            )
        else:
            texto = (
                f"☁️ Usado en Google Drive: {formatear_bytes(cuota.usado_bytes)}  "
                "•  No ocupa tu disco C:"
            )
        self.lbl_subtitulo.configure(text=texto)

    def _al_seleccionar_cuenta_dropdown(self, seleccion: str) -> None:
        for c in self.cuentas_disponibles:
            if c.nombre_mostrar == seleccion:
                guardar_cuenta_activa(c)
                self._aplicar_cuenta_activa(c)
                return

    def _abrir_drive_actual(self) -> None:
        if self.cuenta_activa and self.cuenta_activa.es_nube:
            self._abrir_drive_web()
        elif self.cuenta_activa and os.path.isdir(self.cuenta_activa.ruta):
            os.startfile(self.cuenta_activa.ruta)
        else:
            messagebox.showinfo(
                "Google Drive",
                "Primero elige o abre tu cuenta de Google Drive.",
            )

    def _iniciar_app_drive_y_refrescar(self) -> None:
        if not lanzar_google_drive_ui():
            messagebox.showinfo(
                "Google Drive",
                "No encontramos Google Drive instalado. Ábrelo desde el menú Inicio o usa 'Otra cuenta' para elegir una carpeta.",
            )
            return
        self.lbl_estado.configure(
            text="Abriendo Google Drive... Esperando a que aparezca tu carpeta.",
            text_color=_TEXT_MAIN,
        )
        self.after(3000, self._cargar_cuentas_iniciales)

    def _abrir_modal_otra_cuenta(self) -> None:
        if self.transferencia_en_curso:
            messagebox.showinfo("Espera un momento", "Termina o cancela la transferencia actual primero.")
            return

        info_cache = obtener_info_cache_drivefs()

        modal = ctk.CTkToplevel(self)
        modal.title("Cuentas y espacio en disco")
        modal.geometry("520x470")
        modal.resizable(False, False)
        modal.configure(fg_color=_BG_APP)
        modal.transient(self)
        modal.grab_set()

        ctk.CTkLabel(
            modal,
            text="Cuentas y espacio en tu PC",
            font=ctk.CTkFont(size=18, weight="bold"),
            text_color=_TEXT_MAIN,
        ).pack(anchor="w", padx=22, pady=(16, 4))

        ctk.CTkLabel(
            modal,
            text="Conecta tu cuenta de Google para subir directo a la nube sin llenar tu disco C:, o libera la caché vieja de Google Drive.",
            font=ctk.CTkFont(size=12),
            text_color=_TEXT_MUTED,
            wraplength=475,
            justify="left",
        ).pack(anchor="w", padx=22, pady=(0, 12))

        # 1. Conectar cuenta directa a la nube (recomendado)
        card_nube = ctk.CTkFrame(
            modal,
            corner_radius=10,
            fg_color=_BG_CARD,
            border_width=1,
            border_color=_ACCENT_BLUE,
        )
        card_nube.pack(fill="x", padx=22, pady=(0, 10))

        ctk.CTkLabel(
            card_nube,
            text="☁️ Subida directa a la nube (Recomendado)",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=_TEXT_MAIN,
            anchor="w",
        ).pack(fill="x", padx=14, pady=(10, 2))

        ctk.CTkLabel(
            card_nube,
            text="Usa 0 GB en tu disco C: y cuando llega a 100% ya está listo en drive.google.com.",
            font=ctk.CTkFont(size=12),
            text_color=_TEXT_MUTED,
            anchor="w",
            wraplength=445,
            justify="left",
        ).pack(fill="x", padx=14, pady=(0, 8))

        ctk.CTkButton(
            card_nube,
            text="☁️ + Conectar cuenta de Google (Directo, sin llenar C:)",
            height=38,
            corner_radius=8,
            fg_color=_ACCENT_BLUE,
            hover_color=_ACCENT_BLUE_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: (modal.destroy(), self._iniciar_conexion_google_nube()),
        ).pack(fill="x", padx=14, pady=(0, 10))

        # 2. Liberar caché de Google Drive en C:
        gb_cache = info_cache.bytes_cache / (1024 ** 3)
        gb_libre_c = info_cache.bytes_libres_c / (1024 ** 3)
        card_cache = ctk.CTkFrame(
            modal,
            corner_radius=10,
            fg_color=_BG_CARD,
            border_width=1,
            border_color=_BORDER,
        )
        card_cache.pack(fill="x", padx=22, pady=(0, 10))

        ctk.CTkLabel(
            card_cache,
            text=f"🧹 Espacio en disco C:  ({gb_libre_c:.2f} GB libres)",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=_TEXT_MAIN,
            anchor="w",
        ).pack(fill="x", padx=14, pady=(10, 2))

        lbl_cache_desc = (
            f"La caché temporal de Google Drive ocupa {gb_cache:.2f} GB ({info_cache.archivos_cache} archivos)."
            if info_cache.existe
            else "No se encontró caché local de Google Drive."
        )
        ctk.CTkLabel(
            card_cache,
            text=lbl_cache_desc,
            font=ctk.CTkFont(size=12),
            text_color=_TEXT_MUTED,
            anchor="w",
        ).pack(fill="x", padx=14, pady=(0, 8))

        ctk.CTkButton(
            card_cache,
            text=f"🧹 Liberar caché de Google Drive ({gb_cache:.2f} GB)",
            height=36,
            corner_radius=8,
            fg_color=_ACCENT_GREEN,
            hover_color=_ACCENT_GREEN_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=12, weight="bold"),
            state="normal" if (info_cache.existe and info_cache.bytes_cache > 0) else "disabled",
            command=lambda: self._ejecutar_limpieza_cache_ui(modal),
        ).pack(fill="x", padx=14, pady=(0, 10))

        # 3. Otras acciones simples
        fila_acc = ctk.CTkFrame(modal, fg_color="transparent")
        fila_acc.pack(fill="x", padx=22, pady=(2, 6))

        ctk.CTkButton(
            fila_acc,
            text="🔄 Actualizar cuentas",
            height=36,
            corner_radius=8,
            fg_color=_BTN_NEUTRAL,
            hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: (self._cargar_cuentas_iniciales(), modal.destroy()),
        ).pack(side="left", fill="x", expand=True, padx=(0, 5))

        ctk.CTkButton(
            fila_acc,
            text="📁 Elegir carpeta local...",
            height=36,
            corner_radius=8,
            fg_color=_BTN_NEUTRAL,
            hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self._elegir_carpeta_drive_manual(modal),
        ).pack(side="left", fill="x", expand=True, padx=(5, 0))

        if self.cuenta_activa and self.cuenta_activa.es_nube:
            ctk.CTkButton(
                modal,
                text="Desconectar esta cuenta de la nube",
                height=34,
                corner_radius=8,
                fg_color=_ACCENT_RED,
                hover_color=_ACCENT_RED_HOVER,
                text_color="#ffffff",
                font=ctk.CTkFont(size=12, weight="bold"),
                command=lambda: self._desconectar_cuenta_nube(modal),
            ).pack(fill="x", padx=22, pady=(4, 4))

        ctk.CTkButton(
            modal,
            text="Cambiar sesión de Google Drive local (G:)",
            height=34,
            corner_radius=8,
            fg_color="transparent",
            hover_color=_BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=_BORDER,
            text_color=_TEXT_MUTED,
            font=ctk.CTkFont(size=12),
            command=lambda: self._iniciar_cambio_sesion_google(modal),
        ).pack(fill="x", padx=22, pady=(4, 14))

    def _ejecutar_limpieza_cache_ui(self, modal: ctk.CTkToplevel) -> None:
        modal.destroy()
        self.lbl_estado.configure(
            text="Limpiando caché temporal de Google Drive...",
            text_color=_ACCENT_BLUE,
        )
        self.lbl_metricas.configure(text="Verificando que no haya archivos pendientes de subir...")

        def _worker():
            ok, liberado, msg = limpiar_cache_drivefs(forzar=False)
            self.after(0, self._al_terminar_limpieza_cache, ok, liberado, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _al_terminar_limpieza_cache(self, ok: bool, liberado: int, msg: str) -> None:
        if ok:
            self.lbl_estado.configure(text=f"✅ {msg}", text_color=_ACCENT_GREEN)
            self.lbl_metricas.configure(text="Tu disco C: ya tiene más espacio libre.")
            messagebox.showinfo("Caché liberada", msg)
        else:
            self.lbl_estado.configure(text="No se limpió la caché todavía.", text_color=_ACCENT_AMBER)
            self.lbl_metricas.configure(text=msg)
            messagebox.showwarning("Espera un momento", msg)

    def _iniciar_conexion_google_nube(self) -> None:
        if not localizar_rclone():
            messagebox.showerror(
                "Falta componente",
                "No encontramos rclone.exe en tu computadora.\n"
                "Instálalo con: winget install Rclone.Rclone",
            )
            return

        cancel_ev = threading.Event()
        self.oauth_cancel_event = cancel_ev

        espera = ctk.CTkToplevel(self)
        espera.title("Conectar cuenta de Google")
        espera.geometry("440x210")
        espera.resizable(False, False)
        espera.configure(fg_color=_BG_APP)
        espera.transient(self)
        espera.grab_set()

        ctk.CTkLabel(
            espera,
            text="Abriendo Google en tu navegador...",
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color=_TEXT_MAIN,
        ).pack(pady=(26, 8), padx=20)

        ctk.CTkLabel(
            espera,
            text="Elige tu correo de Google y presiona 'Permitir'.\nLuego vuelve aquí: se conectará automáticamente.",
            font=ctk.CTkFont(size=13),
            text_color=_TEXT_MUTED,
            justify="center",
        ).pack(pady=(0, 18), padx=20)

        def _cancelar():
            cancel_ev.set()
            if espera.winfo_exists():
                espera.destroy()

        ctk.CTkButton(
            espera,
            text="Cancelar",
            width=120,
            height=34,
            corner_radius=8,
            fg_color=_BTN_NEUTRAL,
            hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            command=_cancelar,
        ).pack(pady=(0, 16))

        def _worker():
            try:
                cuenta = conectar_cuenta_google_rclone(cancel_event=cancel_ev)
                self.after(0, self._al_conectar_cuenta_nube, espera, cuenta, "")
            except Exception as exc:
                self.after(0, self._al_conectar_cuenta_nube, espera, None, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _al_conectar_cuenta_nube(
        self,
        espera: ctk.CTkToplevel,
        cuenta: CuentaDrive | None,
        error: str,
    ) -> None:
        self.oauth_cancel_event = None
        if espera.winfo_exists():
            espera.destroy()

        if cuenta is None:
            if error and "cancelada" not in error.lower():
                messagebox.showerror("No se pudo conectar", error)
            return

        guardar_cuenta_activa(cuenta)
        self.cuentas_disponibles = detectar_cuentas_disponibles()
        self._aplicar_cuenta_activa(cuenta)
        self.lbl_estado.configure(
            text=f"✅ ¡Conectado directo a la nube! ({cuenta.email})",
            text_color=_ACCENT_GREEN,
        )
        self.lbl_metricas.configure(
            text="Ahora tus subidas van directo a drive.google.com sin llenar tu disco C:."
        )

    def _desconectar_cuenta_nube(self, modal: ctk.CTkToplevel) -> None:
        if not self.cuenta_activa or not self.cuenta_activa.es_nube:
            return
        email = self.cuenta_activa.email
        if not messagebox.askyesno(
            "Desconectar cuenta",
            f"¿Quieres quitar '{email}' de esta aplicación?\n(Tus archivos en Google Drive no se borran).",
        ):
            return
        eliminar_cuenta_rclone(self.cuenta_activa.remote_id)
        modal.destroy()
        self.cuentas_disponibles = detectar_cuentas_disponibles()
        siguiente = self.cuentas_disponibles[0] if self.cuentas_disponibles else None
        if siguiente:
            guardar_cuenta_activa(siguiente)
        self._aplicar_cuenta_activa(siguiente)

    def _elegir_carpeta_drive_manual(self, modal: ctk.CTkToplevel) -> None:
        carpeta = filedialog.askdirectory(title="Elige la carpeta o disco de Google Drive")
        if not carpeta:
            return
        ruta_norm = os.path.abspath(carpeta)
        disco = ruta_norm[:2].upper() if len(ruta_norm) >= 2 and ruta_norm[1] == ":" else ""
        etiqueta = os.path.basename(ruta_norm.rstrip("\\/")) or disco
        nueva = CuentaDrive(
            email="Carpeta elegida manualmente",
            disco=disco,
            ruta=ruta_norm,
            etiqueta=etiqueta,
        )
        guardar_cuenta_activa(nueva)
        if not any(os.path.abspath(c.ruta).lower() == ruta_norm.lower() for c in self.cuentas_disponibles):
            self.cuentas_disponibles.append(nueva)
        self._aplicar_cuenta_activa(nueva)
        modal.destroy()

    def _iniciar_cambio_sesion_google(self, modal: ctk.CTkToplevel) -> None:
        modal.destroy()
        self.lbl_estado.configure(
            text="Abriendo inicio de sesión de Google Drive en tu navegador...",
            text_color=_ACCENT_BLUE,
        )
        self.lbl_metricas.configure(text="Cuando termines de entrar en el navegador, la cuenta aparecerá aquí automáticamente.")

        def _worker():
            forzar_cambio_cuenta_drive()
            for _ in range(60):
                time.sleep(2)
                nuevas = detectar_cuentas_disponibles()
                if nuevas:
                    self.after(0, self._finalizar_cambio_sesion, nuevas)
                    return
            self.after(0, self._cargar_cuentas_iniciales)

        threading.Thread(target=_worker, daemon=True).start()

    def _finalizar_cambio_sesion(self, cuentas: list[CuentaDrive]) -> None:
        self.cuentas_disponibles = cuentas
        elegida = cuentas[0]
        guardar_cuenta_activa(elegida)
        self._aplicar_cuenta_activa(elegida)
        self.lbl_estado.configure(
            text=f"¡Listo! Conectado a {elegida.nombre_mostrar}.",
            text_color=_ACCENT_GREEN,
        )
        self.lbl_metricas.configure(text="")

    # =================================================================
    # COLA DE SUBIDA Y DESTINO EN DRIVE
    # =================================================================

    def _al_soltar_elementos(self, rutas: list[str]) -> None:
        if self.transferencia_en_curso:
            return
        self._agregar_rutas_a_cola(rutas)
        self.selector_modo.set(_TAB_SUBIR)
        self._cambiar_pestana(_TAB_SUBIR)

    def _elegir_archivos(self) -> None:
        rutas = filedialog.askopenfilenames(title="Elige uno o varios archivos para guardar en Drive")
        if rutas:
            self._agregar_rutas_a_cola(list(rutas))

    def _elegir_carpeta(self) -> None:
        ruta = filedialog.askdirectory(title="Elige una carpeta completa para guardar en Drive")
        if ruta:
            self._agregar_rutas_a_cola([ruta])

    def _agregar_rutas_a_cola(self, rutas: list[str]) -> None:
        existentes = {os.path.normcase(os.path.abspath(p)) for p in self.elementos_subida}
        agregado = False
        carpetas_a_contar: list[str] = []

        for r in rutas:
            abs_r = os.path.abspath(r)
            clave = os.path.normcase(abs_r)
            if os.path.exists(abs_r) and clave not in existentes:
                self.elementos_subida.append(abs_r)
                existentes.add(clave)
                agregado = True
                if os.path.isdir(abs_r):
                    self._rutas_calculando.add(abs_r)
                    carpetas_a_contar.append(abs_r)
                else:
                    try:
                        self.resumen_elementos[abs_r] = (1, os.path.getsize(abs_r))
                    except OSError:
                        self.resumen_elementos[abs_r] = (1, 0)

        if agregado:
            self._mensaje_cola_vacia = "Todavía no elegiste ningún archivo ni carpeta."
            self._refrescar_lista_subida()
            for carpeta in carpetas_a_contar:
                threading.Thread(
                    target=self._worker_calcular_resumen,
                    args=(carpeta,),
                    daemon=True,
                ).start()

    def _worker_calcular_resumen(self, ruta: str) -> None:
        archivos, total_bytes = calcular_resumen_ruta(ruta)
        try:
            self.after(0, self._al_calcular_resumen_ruta, ruta, archivos, total_bytes)
        except Exception:
            pass

    def _al_calcular_resumen_ruta(self, ruta: str, archivos: int, total_bytes: int) -> None:
        self._rutas_calculando.discard(ruta)
        if ruta not in self.elementos_subida:
            return
        self.resumen_elementos[ruta] = (archivos, total_bytes)
        self._refrescar_lista_subida()

    def _quitar_de_cola(self, ruta: str) -> None:
        self.elementos_subida = [p for p in self.elementos_subida if p != ruta]
        self.resumen_elementos.pop(ruta, None)
        self._rutas_calculando.discard(ruta)
        self._refrescar_lista_subida()

    def _limpiar_cola_subida(self) -> None:
        self.elementos_subida.clear()
        self.resumen_elementos.clear()
        self._rutas_calculando.clear()
        self._mensaje_cola_vacia = "Todavía no elegiste ningún archivo ni carpeta."
        self._refrescar_lista_subida()

    def _refrescar_lista_subida(self) -> None:
        for hijo in self.lista_subida_frame.winfo_children():
            hijo.destroy()

        if not self.elementos_subida:
            self.btn_limpiar_lista.pack_forget()
            self.lbl_drop_titulo.configure(
                text="O arrastra archivos y carpetas aquí:"
            )
            vacio = ctk.CTkLabel(
                self.lista_subida_frame,
                text=self._mensaje_cola_vacia,
                font=ctk.CTkFont(size=13),
                text_color=_TEXT_MUTED,
            )
            vacio.pack(pady=24)
        else:
            self.btn_limpiar_lista.pack(side="right")
            total = len(self.elementos_subida)
            total_archivos = 0
            total_bytes = 0
            calculando_alguno = False

            for ruta in self.elementos_subida:
                if ruta in self._rutas_calculando:
                    calculando_alguno = True
                elif ruta in self.resumen_elementos:
                    n_arch, n_bytes = self.resumen_elementos[ruta]
                    total_archivos += n_arch
                    total_bytes += n_bytes

            if calculando_alguno:
                resumen_cab = f"{total} elemento(s)  •  calculando tamaño..."
            elif total_archivos == 0:
                resumen_cab = f"{total} elemento(s)  •  0 archivos"
            else:
                etiq_arch = "archivo" if total_archivos == 1 else "archivos"
                resumen_cab = (
                    f"{total} elemento(s)  •  {total_archivos} {etiq_arch} "
                    f"({formatear_bytes(total_bytes)})"
                )
            self.lbl_drop_titulo.configure(text=resumen_cab)

            for ruta in self.elementos_subida:
                fila = ctk.CTkFrame(
                    self.lista_subida_frame,
                    corner_radius=8,
                    fg_color=_BG_CARD,
                    border_width=1,
                    border_color=_BORDER,
                )
                fila.pack(fill="x", pady=3, padx=2)

                es_dir = os.path.isdir(ruta)
                icono = "📁" if es_dir else "📄"
                nombre = os.path.basename(ruta.rstrip("\\/")) or ruta
                if ruta in self._rutas_calculando:
                    detalle = "Calculando..."
                elif es_dir:
                    if ruta in self.resumen_elementos:
                        n_arch, n_bytes = self.resumen_elementos[ruta]
                        if n_arch == 0:
                            detalle = "Carpeta vacía"
                        else:
                            etiq = "archivo" if n_arch == 1 else "archivos"
                            detalle = f"{n_arch} {etiq} · {formatear_bytes(n_bytes)}"
                    else:
                        detalle = "Carpeta completa"
                else:
                    if ruta in self.resumen_elementos:
                        detalle = formatear_bytes(self.resumen_elementos[ruta][1])
                    else:
                        try:
                            detalle = formatear_bytes(os.path.getsize(ruta))
                        except OSError:
                            detalle = "Archivo"

                ctk.CTkLabel(
                    fila,
                    text=f"{icono}  {nombre}",
                    font=ctk.CTkFont(size=13, weight="bold"),
                    text_color=_TEXT_MAIN,
                    anchor="w",
                ).pack(side="left", fill="x", expand=True, padx=(10, 6), pady=6)

                ctk.CTkLabel(
                    fila,
                    text=detalle,
                    font=ctk.CTkFont(size=12),
                    text_color=_TEXT_MUTED,
                ).pack(side="left", padx=8)

                ctk.CTkButton(
                    fila,
                    text="✕",
                    width=28,
                    height=26,
                    corner_radius=6,
                    fg_color="transparent",
                    hover_color=_BTN_NEUTRAL_HOVER,
                    text_color=_TEXT_MUTED,
                    font=ctk.CTkFont(size=12, weight="bold"),
                    command=lambda r=ruta: self._quitar_de_cola(r),
                ).pack(side="right", padx=6, pady=4)

        self._actualizar_estado_botones()

    def _elegir_destino_en_drive(self) -> None:
        if not self.cuenta_activa:
            messagebox.showinfo(
                "Sin cuenta",
                "Primero conecta una cuenta o carpeta de Google Drive arriba.",
            )
            return
        if self.cuenta_activa.es_nube:
            self._abrir_explorador_carpetas_nube()
            return
        if not os.path.isdir(self.cuenta_activa.ruta):
            messagebox.showinfo(
                "Sin cuenta",
                "No se encontró la carpeta de Google Drive en tu PC.",
            )
            return
        elegida = filedialog.askdirectory(
            title="Elige dentro de qué carpeta de tu Drive quieres guardarlo",
            initialdir=self.carpeta_destino_drive or self.cuenta_activa.ruta,
        )
        if not elegida:
            return
        self.carpeta_destino_drive = os.path.abspath(elegida)
        destinos = dict(self.cfg.get("carpetas_destino_drive", {}))
        destinos[os.path.abspath(self.cuenta_activa.ruta)] = self.carpeta_destino_drive
        self.cfg["carpetas_destino_drive"] = destinos
        self._guardar_preferencias()
        self._actualizar_texto_destino_drive()

    def _abrir_explorador_carpetas_nube(self) -> None:
        if not self.cuenta_activa or not self.cuenta_activa.es_nube:
            return
        remote_id = self.cuenta_activa.remote_id
        estado_nav = {"subruta": (self.carpeta_destino_drive or "").strip("/\\").replace("\\", "/")}

        modal = ctk.CTkToplevel(self)
        modal.title("Elegir carpeta en Google Drive")
        modal.geometry("500x440")
        modal.configure(fg_color=_BG_APP)
        modal.transient(self)
        modal.grab_set()

        nav_bar = ctk.CTkFrame(modal, fg_color="transparent")
        nav_bar.pack(fill="x", padx=16, pady=(14, 6))

        btn_atras = ctk.CTkButton(
            nav_bar,
            text="⬅ Atrás",
            width=78,
            height=30,
            corner_radius=7,
            fg_color=_BTN_NEUTRAL,
            hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        btn_atras.pack(side="left", padx=(0, 8))

        lbl_ruta = ctk.CTkLabel(
            nav_bar,
            text="",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=_TEXT_MAIN,
            anchor="w",
        )
        lbl_ruta.pack(side="left", fill="x", expand=True)

        scroll = ctk.CTkScrollableFrame(modal, fg_color=_BG_CARD, corner_radius=10)
        scroll.pack(fill="both", expand=True, padx=16, pady=(0, 8))

        # Fila para crear nueva carpeta
        nueva_bar = ctk.CTkFrame(modal, fg_color="transparent")
        nueva_bar.pack(fill="x", padx=16, pady=(0, 8))

        entry_nueva = ctk.CTkEntry(
            nueva_bar,
            placeholder_text="Nombre de carpeta nueva...",
            height=34,
            corner_radius=7,
            fg_color=_BG_INNER,
            border_color=_BORDER,
            text_color=_TEXT_MAIN,
            font=ctk.CTkFont(size=12),
        )
        entry_nueva.pack(side="left", fill="x", expand=True, padx=(0, 8))

        def _mostrar_carpetas(ruta_obj: str, nombres: list[str] | None, err: str = "") -> None:
            if not modal.winfo_exists() or estado_nav["subruta"] != ruta_obj:
                return
            for hijo in scroll.winfo_children():
                hijo.destroy()
            if err:
                ctk.CTkLabel(scroll, text=err, text_color=_ACCENT_RED, font=ctk.CTkFont(size=12)).pack(pady=24)
                return
            if not nombres:
                ctk.CTkLabel(
                    scroll,
                    text="No hay subcarpetas aquí.\nPuedes elegir esta carpeta o crear una nueva abajo.",
                    text_color=_TEXT_MUTED,
                    font=ctk.CTkFont(size=12),
                    justify="center",
                ).pack(pady=28)
                return
            for nombre in nombres:
                ctk.CTkButton(
                    scroll,
                    text=f"📁  {nombre}",
                    anchor="w",
                    height=34,
                    corner_radius=7,
                    fg_color=_BG_INNER,
                    hover_color=_BTN_NEUTRAL_HOVER,
                    text_color=_TEXT_MAIN,
                    font=ctk.CTkFont(size=13),
                    command=lambda n=nombre: _cargar(f"{ruta_obj}/{n}" if ruta_obj else n),
                ).pack(fill="x", pady=2, padx=4)

        def _cargar(nueva_ruta: str) -> None:
            estado_nav["subruta"] = nueva_ruta
            lbl_ruta.configure(text=f"Mi unidad / {nueva_ruta}" if nueva_ruta else "Mi unidad (principal)")
            btn_atras.configure(state="normal" if nueva_ruta else "disabled")
            for hijo in scroll.winfo_children():
                hijo.destroy()
            ctk.CTkLabel(
                scroll,
                text="Cargando carpetas de Google Drive...",
                text_color=_TEXT_MUTED,
                font=ctk.CTkFont(size=12),
            ).pack(pady=28)

            def _worker():
                try:
                    carpetas = listar_carpetas_drive(remote_id, nueva_ruta)
                    self.after(0, _mostrar_carpetas, nueva_ruta, carpetas, "")
                except Exception as exc:
                    self.after(0, _mostrar_carpetas, nueva_ruta, None, str(exc))

            threading.Thread(target=_worker, daemon=True).start()

        def _ir_atras() -> None:
            actual = estado_nav["subruta"]
            if "/" in actual:
                _cargar(actual.rsplit("/", 1)[0])
            else:
                _cargar("")

        def _crear_carpeta() -> None:
            nom = entry_nueva.get().strip()
            if not nom:
                return
            if "/" in nom or "\\" in nom:
                messagebox.showwarning("Nombre inválido", "No uses barras (/ o \\) en el nombre.")
                return
            ruta_base = estado_nav["subruta"]
            entry_nueva.delete(0, "end")

            def _worker_crear():
                ok = crear_carpeta_drive(remote_id, ruta_base, nom)
                if ok:
                    self.after(0, _cargar, f"{ruta_base}/{nom}" if ruta_base else nom)
                else:
                    self.after(0, messagebox.showerror, "Error", "No se pudo crear la carpeta.")

            threading.Thread(target=_worker_crear, daemon=True).start()

        def _elegir_actual() -> None:
            self.carpeta_destino_drive = estado_nav["subruta"]
            destinos = dict(self.cfg.get("carpetas_destino_drive", {}))
            destinos[self.cuenta_activa.clave_destino] = self.carpeta_destino_drive
            self.cfg["carpetas_destino_drive"] = destinos
            self._guardar_preferencias()
            self._actualizar_texto_destino_drive()
            modal.destroy()

        btn_atras.configure(command=_ir_atras)

        ctk.CTkButton(
            nueva_bar,
            text="+ Nueva carpeta",
            width=124,
            height=34,
            corner_radius=7,
            fg_color=_BTN_NEUTRAL,
            hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=_crear_carpeta,
        ).pack(side="left")

        ctk.CTkButton(
            modal,
            text="✓ Elegir esta carpeta",
            height=40,
            corner_radius=9,
            fg_color=_ACCENT_GREEN,
            hover_color=_ACCENT_GREEN_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=_elegir_actual,
        ).pack(fill="x", padx=16, pady=(0, 14))

        _cargar(estado_nav["subruta"])

    def _resetear_destino_drive(self) -> None:
        if self.cuenta_activa:
            if self.cuenta_activa.es_nube:
                self.carpeta_destino_drive = ""
                destinos = dict(self.cfg.get("carpetas_destino_drive", {}))
                destinos[self.cuenta_activa.clave_destino] = ""
            else:
                raiz = os.path.abspath(self.cuenta_activa.ruta)
                self.carpeta_destino_drive = raiz
                destinos = dict(self.cfg.get("carpetas_destino_drive", {}))
                destinos[raiz] = raiz
            self.cfg["carpetas_destino_drive"] = destinos
            self._guardar_preferencias()
        self._actualizar_texto_destino_drive()

    def _actualizar_texto_destino_drive(self) -> None:
        if not self.cuenta_activa:
            self.lbl_destino_drive.configure(
                text="Conecta tu Google Drive arriba para elegir destino",
                text_color=_TEXT_MUTED,
            )
            self.btn_destino_raiz.pack_forget()
            return

        if self.cuenta_activa.es_nube:
            sub = (self.carpeta_destino_drive or "").strip("/\\").replace("\\", "/")
            if not sub:
                self.lbl_destino_drive.configure(
                    text="Mi unidad (carpeta principal • Directo en la nube)",
                    text_color=_TEXT_MAIN,
                )
                self.btn_destino_raiz.pack_forget()
            else:
                self.lbl_destino_drive.configure(
                    text=f"Mi unidad / {sub}",
                    text_color=_TEXT_MAIN,
                )
                self.btn_destino_raiz.pack(side="right", padx=(0, 6), pady=8)
            return

        raiz = os.path.abspath(self.cuenta_activa.ruta)
        actual = os.path.abspath(self.carpeta_destino_drive or raiz)
        if actual.lower() == raiz.lower():
            self.lbl_destino_drive.configure(
                text=f"Mi unidad (carpeta principal • {self.cuenta_activa.disco or raiz})",
                text_color=_TEXT_MAIN,
            )
            self.btn_destino_raiz.pack_forget()
        else:
            try:
                rel = os.path.relpath(actual, raiz)
                texto = f"Mi unidad / {rel}" if not rel.startswith("..") else actual
            except ValueError:
                texto = actual
            self.lbl_destino_drive.configure(text=texto, text_color=_TEXT_MAIN)
            self.btn_destino_raiz.pack(side="right", padx=(0, 6), pady=8)

    # =================================================================
    # DESCARGAS (CLIPBOARD Y CARPETA LOCAL)
    # =================================================================

    def _pegar_desde_portapapeles(self) -> None:
        try:
            texto = self.clipboard_get().strip()
        except tk.TclError:
            texto = ""
        if texto:
            self.entry_link.delete(0, "end")
            self.entry_link.insert(0, texto)

    def _elegir_carpeta_descarga(self) -> None:
        carpeta = filedialog.askdirectory(
            title="Elige dónde guardar los archivos descargados",
            initialdir=self.carpeta_descarga,
        )
        if carpeta:
            self.carpeta_descarga = os.path.abspath(carpeta)
            self.lbl_carpeta_descarga.configure(text=self.carpeta_descarga)
            self._guardar_preferencias()

    # =================================================================
    # CONTROL DE TRANSFERENCIAS Y PROGRESO (100% THREAD-SAFE)
    # =================================================================

    def _actualizar_estado_botones(self) -> None:
        if self.transferencia_en_curso:
            self.btn_subir.configure(state="disabled")
            self.btn_descargar.configure(state="disabled")
            self.btn_elegir_archivos.configure(state="disabled")
            self.btn_elegir_carpeta.configure(state="disabled")
            self.btn_limpiar_lista.configure(state="disabled")
            self.btn_cambiar_destino_drive.configure(state="disabled")
            self.menu_cuentas.configure(state="disabled")
            self.btn_otra_cuenta.configure(state="disabled")
            return

        cuenta_valida = bool(
            self.cuenta_activa
            and (
                self.cuenta_activa.es_nube
                or os.path.isdir(self.carpeta_destino_drive)
            )
        )
        puede_subir = bool(self.elementos_subida and cuenta_valida)
        self.btn_subir.configure(state="normal" if puede_subir else "disabled")
        self.btn_descargar.configure(state="normal")
        self.btn_elegir_archivos.configure(state="normal")
        self.btn_elegir_carpeta.configure(state="normal")
        self.btn_limpiar_lista.configure(state="normal")
        self.btn_cambiar_destino_drive.configure(state="normal")
        self.menu_cuentas.configure(
            state="normal" if self.cuentas_disponibles else "disabled"
        )
        self.btn_otra_cuenta.configure(state="normal")

    def _mostrar_boton_cancelar(self) -> None:
        self.btn_accion_footer_sec.pack_forget()
        self.btn_accion_footer.configure(
            text="Cancelar",
            fg_color=_ACCENT_RED,
            hover_color=_ACCENT_RED_HOVER,
            text_color="#ffffff",
            state="normal",
            command=self._cancelar_transferencia,
        )
        self.btn_accion_footer.pack(side="right", padx=(8, 0))

    def _ocultar_boton_footer(self) -> None:
        self.btn_accion_footer.pack_forget()
        self.btn_accion_footer_sec.pack_forget()

    def _restaurar_barra_determinada(self, color=_ACCENT_GREEN, valor: float = 0.0) -> None:
        try:
            self.barra_progreso.stop()
        except Exception:
            pass
        self.barra_progreso.configure(mode="determinate", progress_color=color)
        self.barra_progreso.set(valor)

    def _detener_monitoreo_nube(self) -> None:
        if self.sync_monitor_stop is not None:
            self.sync_monitor_stop.set()
            self.sync_monitor_stop = None

    def _abrir_drive_web(self) -> None:
        webbrowser.open("https://drive.google.com")

    def _mostrar_botones_exito_subida(self, solo_web: bool = False) -> None:
        if solo_web:
            self.btn_accion_footer_sec.pack_forget()
            self.btn_accion_footer.configure(
                text="Ver en la web",
                fg_color=_ACCENT_GREEN,
                hover_color=_ACCENT_GREEN_HOVER,
                text_color="#ffffff",
                state="normal",
                command=self._abrir_drive_web,
            )
            self.btn_accion_footer.pack(side="right", padx=(6, 0))
            return

        self.btn_accion_footer_sec.configure(
            text="Ver en la web",
            fg_color=_BTN_NEUTRAL,
            hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            state="normal",
            command=self._abrir_drive_web,
        )
        self.btn_accion_footer_sec.pack(side="right", padx=(6, 0))
        self.btn_accion_footer.configure(
            text="Abrir carpeta",
            fg_color=_ACCENT_GREEN,
            hover_color=_ACCENT_GREEN_HOVER,
            text_color="#ffffff",
            state="normal",
            command=self._abrir_ultima_carpeta,
        )
        self.btn_accion_footer.pack(side="right", padx=(6, 0))

    def _iniciar_monitoreo_nube(self, disco: str, resumen: str, duracion_seg: float) -> None:
        self._detener_monitoreo_nube()
        stop_ev = threading.Event()
        self.sync_monitor_stop = stop_ev

        self.barra_progreso.configure(mode="indeterminate", progress_color=_ACCENT_BLUE)
        self.barra_progreso.start()
        self.lbl_estado.configure(
            text=f"Copiado a tu Drive ({resumen} en {duracion_seg:.1f} s). Subiendo a la web...",
            text_color=_ACCENT_BLUE,
        )
        self.lbl_metricas.configure(
            text="Esperando confirmación de Google Drive para escritorio..."
        )
        self._mostrar_botones_exito_subida()

        def _worker():
            # Pausa inicial para que DriveFS detecte los archivos nuevos en G:\
            if stop_ev.wait(2.0):
                return

            ceros_consecutivos = 0
            no_disp_consecutivos = 0

            for _ in range(450):  # Hasta ~15 minutos
                if stop_ev.is_set():
                    return

                estado = consultar_estado_sincronizacion_nube(disco)
                if not estado.disponible:
                    no_disp_consecutivos += 1
                    if no_disp_consecutivos >= 3:
                        try:
                            self.after(0, self._al_finalizar_monitoreo_sin_datos, stop_ev, resumen, duracion_seg)
                        except Exception:
                            pass
                        return
                else:
                    no_disp_consecutivos = 0
                    if estado.pendientes > 0:
                        ceros_consecutivos = 0
                        try:
                            self.after(0, self._al_actualizar_nube_pendiente, stop_ev, estado.pendientes)
                        except Exception:
                            pass
                    else:
                        ceros_consecutivos += 1
                        if ceros_consecutivos >= 2:
                            try:
                                self.after(0, self._al_sincronizar_nube, stop_ev)
                            except Exception:
                                pass
                            return

                if stop_ev.wait(2.0):
                    return

        threading.Thread(target=_worker, daemon=True).start()

    def _al_actualizar_nube_pendiente(self, stop_ev: threading.Event, pendientes: int) -> None:
        if stop_ev is not self.sync_monitor_stop or stop_ev.is_set():
            return
        etiq = "elemento pendiente" if pendientes == 1 else "elementos pendientes"
        self.lbl_estado.configure(
            text="Subiendo a drive.google.com...",
            text_color=_ACCENT_BLUE,
        )
        self.lbl_metricas.configure(
            text=f"Google Drive está subiendo {pendientes} {etiq} a internet. No apagues la PC todavía."
        )

    def _al_sincronizar_nube(self, stop_ev: threading.Event) -> None:
        if stop_ev is not self.sync_monitor_stop or stop_ev.is_set():
            return
        self.sync_monitor_stop = None
        self._restaurar_barra_determinada(_ACCENT_GREEN, 1.0)
        self.lbl_estado.configure(
            text="✅ ¡Listo! Ya está subido en drive.google.com",
            text_color=_ACCENT_GREEN,
        )
        self.lbl_metricas.configure(
            text="Todos tus archivos quedaron sincronizados en la nube."
        )
        self._mostrar_botones_exito_subida()

    def _al_finalizar_monitoreo_sin_datos(
        self, stop_ev: threading.Event, resumen: str, duracion_seg: float
    ) -> None:
        if stop_ev is not self.sync_monitor_stop or stop_ev.is_set():
            return
        self.sync_monitor_stop = None
        self._restaurar_barra_determinada(_ACCENT_GREEN, 1.0)
        self.lbl_estado.configure(
            text=f"¡Copiado a tu carpeta de Drive! ({resumen} en {duracion_seg:.1f} s)",
            text_color=_ACCENT_GREEN,
        )
        self.lbl_metricas.configure(
            text="Google Drive (ícono junto al reloj) ahora lo sube a drive.google.com en segundo plano."
        )
        self._mostrar_botones_exito_subida()

    def _cancelar_transferencia(self) -> None:
        if self.cancel_event and not self.cancel_event.is_set():
            self.cancel_event.set()
            self.btn_accion_footer.configure(state="disabled", text="Cancelando...")
            self.lbl_estado.configure(
                text="Cancelando transferencia, espera un segundo...",
                text_color=_ACCENT_AMBER,
            )

    def _iniciar_subida(self) -> None:
        if self.transferencia_en_curso:
            return
        if not self.cuenta_activa:
            messagebox.showwarning("Sin cuenta", "Primero conecta una cuenta o carpeta de Google Drive.")
            return
        if not self.cuenta_activa.es_nube and not os.path.isdir(self.carpeta_destino_drive):
            messagebox.showwarning("Sin cuenta", "No se encontró la carpeta de Google Drive en tu PC.")
            return
        if not self.elementos_subida:
            messagebox.showwarning("Sin archivos", "Primero elige o arrastra archivos o carpetas.")
            return

        self._detener_monitoreo_nube()
        self.transferencia_en_curso = True
        self.ultima_subida_fue_nube = self.cuenta_activa.es_nube
        self.cancel_event = threading.Event()
        self.ultimos_errores = []
        self.ultima_carpeta_resultado = "" if self.cuenta_activa.es_nube else self.carpeta_destino_drive
        self._actualizar_estado_botones()
        self._mostrar_boton_cancelar()

        self._restaurar_barra_determinada(
            _ACCENT_BLUE if self.cuenta_activa.es_nube else _ACCENT_GREEN,
            0.0,
        )
        self.lbl_estado.configure(
            text=(
                "Subiendo directo a drive.google.com..."
                if self.cuenta_activa.es_nube
                else "Preparando archivos para guardar en tu Drive..."
            ),
            text_color=_TEXT_MAIN,
        )
        self.lbl_metricas.configure(text="")

        rutas = list(self.elementos_subida)
        destino = self.carpeta_destino_drive
        saltar = bool(self.saltar_var.get())
        cancel_ev = self.cancel_event
        es_nube = self.cuenta_activa.es_nube
        remote_id = self.cuenta_activa.remote_id

        def _worker():
            try:
                if es_nube:
                    res = subir_elementos_rclone(
                        rutas_origen=rutas,
                        remote_id=remote_id,
                        subruta_destino=destino,
                        saltar_existentes=saltar,
                        cancel_event=cancel_ev,
                        callback_progreso=lambda p: self.after(0, self._actualizar_progreso_ui, p, "Subiendo"),
                    )
                else:
                    res = subir_elementos(
                        rutas_origen=rutas,
                        carpeta_destino_drive=destino,
                        saltar_existentes=saltar,
                        max_workers=6,
                        cancel_event=cancel_ev,
                        callback_progreso=lambda p: self.after(0, self._actualizar_progreso_ui, p, "Guardando"),
                    )
                self.after(0, self._al_terminar_subida, res)
            except Exception as exc:
                logger.exception("Fallo en subida")
                msg = str(exc)
                self.after(0, self._al_ocurrir_error_transferencia, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _iniciar_descarga(self) -> None:
        if self.transferencia_en_curso:
            return
        enlace = self.entry_link.get().strip()
        if not enlace:
            messagebox.showwarning("Falta el enlace", "Pega primero un enlace de Google Drive.")
            return

        self._detener_monitoreo_nube()
        self.transferencia_en_curso = True
        self.cancel_event = threading.Event()
        self.ultimos_errores = []
        self.ultima_carpeta_resultado = self.carpeta_descarga
        self._actualizar_estado_botones()
        self._mostrar_boton_cancelar()

        self._restaurar_barra_determinada(_ACCENT_BLUE, 0.0)
        self.lbl_estado.configure(
            text="Conectando con Google Drive...",
            text_color=_TEXT_MAIN,
        )
        self.lbl_metricas.configure(text="")

        destino = self.carpeta_descarga
        cancel_ev = self.cancel_event

        def _worker():
            try:
                res = descargar_desde_enlace(
                    url_o_id=enlace,
                    carpeta_destino=destino,
                    num_hilos=8,
                    cancel_event=cancel_ev,
                    callback_progreso=lambda p: self.after(0, self._actualizar_progreso_ui, p, "Descargando"),
                )
                self.after(0, self._al_terminar_descarga, res)
            except Exception as exc:
                logger.exception("Fallo en descarga")
                msg = str(exc)
                self.after(0, self._al_ocurrir_error_transferencia, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _actualizar_progreso_ui(self, prog: ProgresoTransferencia, accion: str) -> None:
        if not self.transferencia_en_curso:
            return
        if self.cancel_event and self.cancel_event.is_set():
            return

        if prog.total_bytes > 0:
            pct = min(1.0, prog.actual_bytes / prog.total_bytes)
            self.barra_progreso.set(pct)
            pct_txt = f"{pct * 100:.0f}%"
        else:
            pct_txt = "..."

        if prog.total_archivos > 1:
            self.lbl_estado.configure(
                text=f"{accion} {prog.archivos_completados} de {prog.total_archivos}: {prog.archivo_actual}",
                text_color=_TEXT_MAIN,
            )
        elif prog.archivo_actual:
            self.lbl_estado.configure(
                text=f"{accion}: {prog.archivo_actual}",
                text_color=_TEXT_MAIN,
            )

        partes = [pct_txt]
        if prog.total_bytes > 0:
            partes.append(f"{formatear_bytes(prog.actual_bytes)} de {formatear_bytes(prog.total_bytes)}")
        elif prog.actual_bytes > 0:
            partes.append(formatear_bytes(prog.actual_bytes))

        if prog.velocidad_mbs >= 0.1:
            partes.append(f"{prog.velocidad_mbs:.1f} MB/s")
        if prog.eta_seg >= 1:
            partes.append(f"Faltan {formatear_tiempo(prog.eta_seg)}")

        self.lbl_metricas.configure(text="  •  ".join(partes))

    def _al_terminar_subida(self, res: ResultadoSubida) -> None:
        self.transferencia_en_curso = False
        self.cancel_event = None
        self.ultimos_errores = list(res.errores)
        self._actualizar_estado_botones()

        if res.cancelado:
            self.barra_progreso.set(0)
            self.lbl_estado.configure(text="Subida cancelada.", text_color=_ACCENT_AMBER)
            self.lbl_metricas.configure(
                text=f"Se alcanzaron a guardar {res.completados} archivo(s) antes de cancelar."
            )
            self._ocultar_boton_footer()
            return

        if res.total_archivos == 0 and not res.errores:
            self.barra_progreso.set(0)
            self.lbl_estado.configure(
                text="Las carpetas elegidas están vacías.",
                text_color=_ACCENT_AMBER,
            )
            self.lbl_metricas.configure(text="No había archivos para guardar.")
            self._ocultar_boton_footer()
            return

        self.barra_progreso.set(1.0)
        if res.errores:
            self.lbl_estado.configure(
                text=f"Terminó con {len(res.errores)} aviso(s). Guardados: {res.completados}, ya estaban: {res.omitidos}.",
                text_color=_ACCENT_AMBER,
            )
            self.lbl_metricas.configure(
                text=f"Tiempo: {res.duracion_seg:.1f} s  •  Haz clic en 'Ver detalles' para ver qué falló."
            )
            self.btn_accion_footer.configure(
                text="Ver detalles",
                fg_color=_BTN_NEUTRAL,
                hover_color=_BTN_NEUTRAL_HOVER,
                text_color=_TEXT_MAIN,
                state="normal",
                command=self._mostrar_detalles_errores,
            )
            self.btn_accion_footer.pack(side="right", padx=(10, 0))
            return

        partes_resumen = []
        if res.completados:
            partes_resumen.append(f"{res.completados} guardado(s)")
        if res.omitidos:
            partes_resumen.append(f"{res.omitidos} ya estaban iguales")
        resumen = ", ".join(partes_resumen) or "0 archivos"

        # Mejora 4: limpiar la lista automáticamente tras una subida exitosa sin errores
        self.elementos_subida.clear()
        self.resumen_elementos.clear()
        self._rutas_calculando.clear()
        self._mensaje_cola_vacia = "¡Guardado! Arrastra o elige más archivos cuando quieras."
        self._refrescar_lista_subida()

        # Mejora 3: si fue subida directa en la nube, ya terminó 100% en drive.google.com
        if self.ultima_subida_fue_nube:
            self._restaurar_barra_determinada(_ACCENT_GREEN, 1.0)
            self.lbl_estado.configure(
                text="✅ ¡Listo! Ya está subido en drive.google.com",
                text_color=_ACCENT_GREEN,
            )
            self.lbl_metricas.configure(
                text=f"{resumen} en {res.duracion_seg:.1f} s  •  0 GB usados en tu disco C:"
            )
            self._mostrar_botones_exito_subida(solo_web=True)
            if self.cuenta_activa and self.cuenta_activa.es_nube:
                self._refrescar_cuota_nube(self.cuenta_activa.remote_id)
            return

        # Si fue copia local a G:\, monitorear sincronización real hacia drive.google.com
        if res.completados > 0 and self.cuenta_activa and self.cuenta_activa.disco:
            self._iniciar_monitoreo_nube(self.cuenta_activa.disco, resumen, res.duracion_seg)
            return

        self._restaurar_barra_determinada(_ACCENT_GREEN, 1.0)
        self.lbl_estado.configure(
            text=f"¡Listo! {resumen} en {res.duracion_seg:.1f} s.",
            text_color=_ACCENT_GREEN,
        )
        self.lbl_metricas.configure(
            text="No había cambios nuevos para subir a internet."
        )
        self._mostrar_botones_exito_subida()

    def _al_terminar_descarga(self, res: ResultadoDescarga) -> None:
        self.transferencia_en_curso = False
        self.cancel_event = None
        self._actualizar_estado_botones()

        if res.cancelado:
            self.barra_progreso.set(0)
            self.lbl_estado.configure(text="Descarga cancelada.", text_color=_ACCENT_AMBER)
            self.lbl_metricas.configure(text=_METRICAS_INICIO)
            self._ocultar_boton_footer()
            return

        if not res.ok:
            self.barra_progreso.set(0)
            self.lbl_estado.configure(text="No se pudo descargar.", text_color=_ACCENT_RED)
            self.lbl_metricas.configure(text=res.error)
            self._ocultar_boton_footer()
            return

        self.barra_progreso.set(1.0)
        nombre = os.path.basename(res.ruta_archivo)
        self.ultima_carpeta_resultado = os.path.dirname(res.ruta_archivo)
        self.lbl_estado.configure(
            text=f"¡Descarga lista! {nombre}",
            text_color=_ACCENT_GREEN,
        )
        self.lbl_metricas.configure(
            text=f"{formatear_bytes(res.bytes_descargados)} en {res.duracion_seg:.1f} s  •  Guardado en {self.ultima_carpeta_resultado}"
        )
        self.btn_accion_footer.configure(
            text="Abrir carpeta",
            fg_color=_ACCENT_BLUE,
            hover_color=_ACCENT_BLUE_HOVER,
            text_color="#ffffff",
            state="normal",
            command=self._abrir_ultima_carpeta,
        )
        self.btn_accion_footer.pack(side="right", padx=(10, 0))

    def _al_ocurrir_error_transferencia(self, mensaje: str) -> None:
        self.transferencia_en_curso = False
        self.cancel_event = None
        self._actualizar_estado_botones()
        self.barra_progreso.set(0)
        self.lbl_estado.configure(text="Ocurrió un problema.", text_color=_ACCENT_RED)
        self.lbl_metricas.configure(text=mensaje)
        self._ocultar_boton_footer()

    def _abrir_ultima_carpeta(self) -> None:
        if self.ultima_carpeta_resultado and os.path.isdir(self.ultima_carpeta_resultado):
            os.startfile(self.ultima_carpeta_resultado)

    def _mostrar_detalles_errores(self) -> None:
        modal = ctk.CTkToplevel(self)
        modal.title("Archivos que no se pudieron copiar")
        modal.geometry("560x360")
        modal.configure(fg_color=_BG_APP)
        modal.transient(self)
        modal.grab_set()

        ctk.CTkLabel(
            modal,
            text=f"Hubo problema con {len(self.ultimos_errores)} archivo(s):",
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color=_TEXT_MAIN,
        ).pack(anchor="w", padx=18, pady=(16, 8))

        scroll = ctk.CTkScrollableFrame(modal, fg_color=_BG_CARD)
        scroll.pack(fill="both", expand=True, padx=18, pady=(0, 12))

        for err in self.ultimos_errores:
            item = ctk.CTkFrame(scroll, fg_color=_BG_INNER, corner_radius=8)
            item.pack(fill="x", pady=4, padx=4)
            ctk.CTkLabel(
                item,
                text=os.path.basename(err.ruta) or err.ruta,
                font=ctk.CTkFont(size=12, weight="bold"),
                text_color=_TEXT_MAIN,
                anchor="w",
            ).pack(fill="x", padx=10, pady=(6, 0))
            ctk.CTkLabel(
                item,
                text=f"{err.motivo}\n{err.ruta}",
                font=ctk.CTkFont(size=11),
                text_color=_TEXT_MUTED,
                anchor="w",
                justify="left",
                wraplength=490,
            ).pack(fill="x", padx=10, pady=(0, 6))

        ctk.CTkButton(
            modal,
            text="Cerrar",
            width=110,
            height=34,
            fg_color=_BTN_NEUTRAL,
            hover_color=_BTN_NEUTRAL_HOVER,
            text_color=_TEXT_MAIN,
            command=modal.destroy,
        ).pack(pady=(0, 14))
