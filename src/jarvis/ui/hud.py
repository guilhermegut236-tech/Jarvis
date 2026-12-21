"""HUD flutuante do Jarvis — ilha dinâmica (Dynamic Island) em PySide6.

- Janela 100% transparente (sem caixa preta): só a pílula de vidro fosco aparece.
- Ilha horizontal compacta: orbe + texto + seta; hover mostra a dica de uso.
- Estados: Em espera (orbe + "Jarvis"), Ouvindo (ciano, ondas dos dois lados),
  Pensando/Executando (âmbar, spinners), Falando (verde, onda à direita),
  Adormecido (wake word) e Pausado.
- Legendas e histórico ficam ocultos por padrão; expandem no clique da seta
  (ou no menu "Mostrar transcrição"/durante atividade).
- Campo de texto (Ctrl+Alt+T), menu de contexto (botão direito), bandeja e atalhos globais.

A HUD roda na thread principal do Qt. O núcleo assíncrono (`JarvisRuntime`) roda
em uma thread própria com seu event loop e se comunica apenas pelo `EventBus`.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import math
import os
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

log = logging.getLogger("jarvis.hud")

_MENU_STYLE = """
QMenu {
    background-color: #0f172a;
    color: #e2e8f0;
    border: 1px solid #334155;
    border-radius: 8px;
    padding: 5px;
    font-size: 12px;
}
QMenu::item {
    padding: 6px 20px 6px 14px;
    border-radius: 6px;
}
QMenu::item:selected {
    background-color: rgba(34, 211, 238, 0.22);
}
QMenu::separator {
    height: 1px;
    background: #334155;
    margin: 4px 8px;
}
"""

# ------------------------------------------------------------------ paleta/estado
STATE_COLORS: dict[str, tuple[int, int, int]] = {
    "standby": (0, 210, 255),       # ciano (borda glow da ilha em espera)
    "paused": (100, 116, 139),      # cinza-azulado
    "sleep": (100, 116, 139),       # adormecido (wake word)
    "connecting": (245, 158, 11),   # âmbar
    "thinking": (245, 158, 11),     # âmbar/laranja
    "executing": (245, 158, 11),    # ferramenta em execução (âmbar/laranja)
    "speaking": (52, 211, 153),     # verde
    "listening": (0, 210, 255),     # ciano/azul
    "error": (239, 68, 68),         # vermelho
}

STATE_LABELS = {
    "standby": "Jarvis",
    "paused": "Pausado",
    "sleep": "Adormecido",
    "connecting": "Conectando...",
    "thinking": "Pensando...",
    "speaking": "Falando...",
    "listening": "Ouvindo...",
    "error": "Erro de conexão",
}

TOOL_LABELS = {
    "open_app": "Abrindo aplicativo…",
    "open_url": "Abrindo site…",
    "open_path": "Abrindo arquivo…",
    "type_text": "Digitando…",
    "press_keys": "Pressionando teclas…",
    "mouse_click": "Clicando…",
    "move_mouse": "Movendo o mouse…",
    "scroll": "Rolando a tela…",
    "look_at_screen": "Olhando a tela…",
    "take_screenshot": "Capturando a tela…",
    "search_files": "Procurando arquivos…",
    "read_file": "Lendo arquivo…",
    "write_file": "Salvando arquivo…",
    "copy_path": "Copiando…",
    "move_path": "Movendo…",
    "delete_path": "Enviando para a lixeira…",
    "run_command": "Executando comando…",
    "search_notes": "Pesquisando no cofre…",
    "read_note": "Lendo nota…",
    "create_note": "Criando nota…",
    "add_task": "Anotando tarefa…",
    "list_tasks": "Consultando tarefas…",
    "complete_task": "Concluindo tarefa…",
    "remember": "Guardando na memória…",
    "read_memory": "Consultando a memória…",
    "daily_note_append": "Anotando no diário…",
    "daily_note_read": "Lendo a nota de hoje…",
    "set_reminder": "Criando lembrete…",
    "set_timer": "Iniciando timer…",
    "list_reminders": "Consultando lembretes…",
    "cancel_reminder": "Cancelando lembrete…",
    "create_agent": "Criando agente…",
    "list_agents": "Consultando agentes…",
    "remove_agent": "Removendo agente…",
    "browser_open": "Abrindo navegador…",
    "browser_read": "Lendo a página…",
    "browser_click": "Clicando na página…",
    "browser_type": "Digitando na página…",
    "browser_screenshot": "Fotografando a página…",
    "browser_close": "Fechando navegador…",
    "run_python": "Executando Python…",
    "modify_source_file": "Editando o código do Jarvis…",
    "get_system_status": "Verificando o PC…",
    "set_volume": "Ajustando o volume…",
    "media_control": "Controlando a mídia…",
    "list_windows": "Olhando as janelas…",
    "focus_window": "Focando a janela…",
    "close_window": "Fechando janela…",
    "list_processes": "Listando processos…",
    "kill_process": "Encerrando processo…",
    "clipboard_get": "Lendo a área de transferência…",
    "clipboard_set": "Copiando texto…",
}

# -------------------------------------------------------------- estilo global
_STYLE = """
QLabel#caption {
    color: #f1f5f9;
    font-size: 12px;
    background-color: rgba(9, 15, 28, 0.84);
    border: 1px solid rgba(0, 210, 255, 0.22);
    border-radius: 12px;
    padding: 6px 12px;
}
QLabel#transcript {
    color: #cbd5e1;
    font-size: 11px;
    background-color: rgba(9, 15, 28, 0.88);
    border: 1px solid rgba(0, 210, 255, 0.18);
    border-radius: 12px;
    padding: 7px 10px;
}
QLabel#banner {
    color: #fecaca;
    background-color: rgba(30, 12, 16, 0.9);
    border: 1px solid rgba(239, 68, 68, 0.55);
    border-radius: 12px;
    padding: 6px 10px;
    font-size: 10px;
}
QLabel#banner[kind="warning"] {
    color: #fde68a;
    background-color: rgba(32, 22, 8, 0.9);
    border: 1px solid rgba(245, 158, 11, 0.5);
}
QLabel#banner[kind="info"] {
    color: #a5f3fc;
    background-color: rgba(8, 24, 32, 0.9);
    border: 1px solid rgba(0, 210, 255, 0.42);
}
QLineEdit#textInput {
    background-color: rgba(9, 15, 28, 0.92);
    border: 1px solid rgba(0, 210, 255, 0.35);
    border-radius: 14px;
    padding: 6px 12px;
    color: #f8fafc;
    font-size: 12px;
    selection-background-color: rgba(0, 210, 255, 0.45);
}
QLineEdit#textInput:focus {
    border: 1px solid rgba(0, 210, 255, 0.85);
}
QPushButton#sendButton {
    background-color: rgba(0, 210, 255, 0.18);
    border: 1px solid rgba(0, 210, 255, 0.55);
    border-radius: 14px;
    color: #a5f3fc;
    padding: 6px 12px;
    font-weight: 600;
    font-size: 11px;
}
QPushButton#sendButton:hover {
    background-color: rgba(0, 210, 255, 0.34);
}
"""

PILL_HINT = "Dica: Arraste para mover • Clique para pausar • Botão direito: menu"


# ------------------------------------------------------------------ utilidades de cor
def _clamp(value: float) -> int:
    return max(0, min(255, int(round(value))))


def _mix(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return (
        _clamp(c1[0] + (c2[0] - c1[0]) * t),
        _clamp(c1[1] + (c2[1] - c1[1]) * t),
        _clamp(c1[2] + (c2[2] - c1[2]) * t),
    )


def _lighten(c: tuple[int, int, int] | QColor, t: float) -> tuple[int, int, int]:
    if isinstance(c, QColor):
        c = (c.red(), c.green(), c.blue())
    return _mix(c, (255, 255, 255), t)


def _darken(c: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return _mix(c, (8, 10, 26), t)


def _rgba(c: tuple[int, int, int], alpha: int) -> QColor:
    return QColor(c[0], c[1], c[2], max(0, min(255, int(alpha))))


def _icon_path() -> Path:
    return Path(__file__).resolve().parent.parent / "assets" / "jarvis.ico"


def _app_icon() -> QIcon:
    path = _icon_path()
    if path.exists():
        icon = QIcon(str(path))
        if not icon.isNull():
            return icon
    # fallback: ícone "J" simples
    pix = QPixmap(64, 64)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(QPen(QColor(0, 210, 255), 8, Qt.SolidLine, Qt.RoundCap))
    painter.drawText(QRectF(0, 0, 64, 64), Qt.AlignCenter, "J")
    painter.end()
    return QIcon(pix)


# ------------------------------------------------------------------ sinais (thread-safe)
class _Signals(QObject):
    bus_event = Signal(object)
    hotkey_mute = Signal()
    hotkey_interrupt = Signal()
    hotkey_hud = Signal()
    hotkey_text = Signal()


# ------------------------------------------------------------------ ilha dinâmica
class IslandWidget(QWidget):
    """Pílula flutuante de vidro fosco desenhada à mão (sem fundo de janela).

    O widget mede o próprio conteúdo (texto do estado) e desenha o orbe, as
    animações e a seta de expandir/recolher. O brilho externo é desenhado na
    margem transparente ao redor da pílula.
    """

    PILL_H = 44.0
    GLOW_PAD = 9.0
    FONT_PX = 14
    _ARROW_MODES = ("standby", "paused", "sleep", "error")

    def __init__(self, hud: "JarvisHUD") -> None:
        super().__init__(hud)
        self.hud = hud
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_Hover, True)
        self.setToolTip(PILL_HINT)
        self._pressed = False
        self._dragging = False
        self._hovered = False
        self._press_global = QPoint()
        self._level = 0.0    # nível suavizado (o que é desenhado)
        self._target = 0.0   # nível alvo (bruto do microfone)
        self._pill_rect = QRectF()
        self._arrow_rect = QRectF()
        self._sync_size()

    # ---- estado / medidas ----------------------------------------------------
    def mode(self) -> str:
        state = self.hud.display_state
        if state == "thinking" and self.hud._tool_stack:
            return "executing"
        return state

    def _pill_text(self) -> str:
        mode = self.mode()
        if mode == "standby":
            return "Jarvis"
        if mode == "executing":
            return "Executando..."
        return STATE_LABELS.get(mode, "Jarvis")

    def _pill_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(self.FONT_PX)
        font.setWeight(QFont.DemiBold)
        return font

    def _text_width(self, text: str) -> float:
        return float(QFontMetricsF(self._pill_font()).horizontalAdvance(text))

    def _metrics(self) -> dict:
        mode = self.mode()
        text = self._pill_text()
        tw = math.ceil(self._text_width(text))
        if mode in self._ARROW_MODES:
            left, gap_l, gap_r, right = 22.0, 9.0, 9.0, 12.0
        elif mode == "listening":
            left, gap_l, gap_r, right = 26.0, 8.0, 8.0, 26.0
        elif mode == "speaking":
            left, gap_l, gap_r, right = 14.0, 8.0, 10.0, 58.0
        else:  # thinking / executing / connecting
            left, gap_l, gap_r, right = 16.0, 9.0, 9.0, 16.0
        pad = 15.0
        pill_w = pad + left + gap_l + tw + gap_r + right + pad
        return {
            "mode": mode,
            "text": text,
            "tw": tw,
            "left": left,
            "gap_l": gap_l,
            "gap_r": gap_r,
            "right": right,
            "pad": pad,
            "pill_w": pill_w,
            "pill_h": self.PILL_H,
        }

    def sync_size(self) -> None:
        """Ajusta o tamanho do widget ao texto do estado atual."""
        self._sync_size()

    def _sync_size(self) -> None:
        m = self._metrics()
        width = int(math.ceil(m["pill_w"] + 2.0 * self.GLOW_PAD))
        height = int(round(self.PILL_H + 2.0 * self.GLOW_PAD))
        if self.width() != width or self.height() != height or self.minimumWidth() != width:
            self.setFixedSize(width, height)

    # ---- nível de áudio ----------------------------------------------------
    def set_audio_level(self, value: float) -> None:
        """Define o nível alvo (0.0-1.0). A suavização acontece em `step`."""
        self._target = max(0.0, min(1.0, float(value)))

    def step(self) -> None:
        """Aproxima o nível suavizado do alvo e repinta a animação."""
        cur, tgt = self._level, self._target
        rate = 0.40 if tgt > cur else 0.10  # ataque rápido, decaimento lento
        nxt = cur + (tgt - cur) * rate
        if abs(tgt - nxt) < 0.004:
            nxt = tgt
        self._level = nxt
        self.update()

    # ---- interação ----------------------------------------------------------
    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 (API Qt)
        if event.button() == Qt.LeftButton:
            self._pressed = True
            self._dragging = False
            self._press_global = event.globalPosition().toPoint()
            self.hud._drag_offset = self._press_global - self.hud.frameGeometry().topLeft()
        elif event.button() == Qt.RightButton:
            self.hud.show_context_menu(event.globalPosition().toPoint())
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._pressed and (event.buttons() & Qt.LeftButton):
            global_pos = event.globalPosition().toPoint()
            if not self._dragging and (global_pos - self._press_global).manhattanLength() >= 4:
                self._dragging = True
            if self._dragging:
                self.hud.move(global_pos - self.hud._drag_offset)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and self._pressed:
            self._pressed = False
            if self._dragging:
                self.hud.save_position()
            elif self.mode() in self._ARROW_MODES and self._arrow_rect.contains(event.position()):
                self.hud.toggle_expanded()
            else:
                self.hud.on_orb_clicked()
            self._dragging = False
        event.accept()

    # ---- pintura -------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)

        m = self._metrics()
        mode = m["mode"]
        accent = STATE_COLORS.get(mode, STATE_COLORS["standby"])
        t = self.hud.phase
        level = self._level
        active = mode in ("listening", "thinking", "executing", "speaking", "connecting")
        dim = mode in ("paused", "sleep")

        pill = QRectF(self.GLOW_PAD, self.GLOW_PAD, m["pill_w"], m["pill_h"])
        self._pill_rect = pill
        radius = pill.height() / 2.0
        cy = pill.center().y()

        # ---- 1) glow externo (halo da borda) --------------------------------
        pulse_speed = 3.2 if mode in ("listening", "speaking") else 2.2
        pulse = 0.5 + 0.5 * math.sin(t * pulse_speed)
        if mode == "standby":
            intensity = 0.55 + 0.12 * pulse
        elif active:
            intensity = 0.75 + 0.25 * pulse
        elif mode == "error":
            intensity = 0.72
        else:
            intensity = 0.30
        if self._hovered:
            intensity = min(1.0, intensity + 0.18)

        painter.setBrush(Qt.NoBrush)
        for spread, base_alpha, pen_w in ((8.0, 12, 4.0), (4.8, 22, 3.0), (2.0, 44, 2.0)):
            alpha = int(base_alpha * intensity * (1.25 if active else 1.0))
            painter.setPen(QPen(_rgba(accent, alpha), pen_w))
            painter.drawRoundedRect(
                pill.adjusted(-spread, -spread, spread, spread), radius + spread, radius + spread
            )

        # ---- 2) corpo de vidro fosco (transparência + brilho superior) -------
        tint_mix = 0.10 if active else 0.05
        top = _mix((30, 42, 60), accent, tint_mix)
        mid = _mix((14, 23, 38), accent, 0.07 if active else 0.03)
        body = QLinearGradient(pill.topLeft(), pill.bottomLeft())
        body.setColorAt(0.0, _rgba(top, 226 if active else 210))
        body.setColorAt(0.52, _rgba(mid, 232 if active else 216))
        body.setColorAt(1.0, QColor(6, 11, 21, 228 if active else 212))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(body))
        painter.drawRoundedRect(pill, radius, radius)

        # brilho especular (vidro)
        sheen = QLinearGradient(pill.topLeft(), pill.bottomLeft())
        sheen.setColorAt(0.0, QColor(255, 255, 255, 46 if active else 34))
        sheen.setColorAt(0.42, QColor(255, 255, 255, 0))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setBrush(QBrush(sheen))
        painter.drawRoundedRect(pill.adjusted(0.9, 0.9, -0.9, -0.9), radius - 0.9, radius - 0.9)

        # tinta do estado
        wash = _rgba(accent, 28 if active else 12)
        painter.setBrush(wash)
        painter.drawRoundedRect(pill, radius, radius)

        # ---- 3) borda com glow ------------------------------------------------
        if mode == "standby":
            border = QColor(0, 210, 255, 89)      # rgba(0, 210, 255, 0.35)
        elif active:
            border = _rgba(accent, 150 + int(55 * pulse))
        elif mode == "error":
            border = _rgba(accent, 150)
        else:
            border = _rgba(accent, 70)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(border, 1.4))
        painter.drawRoundedRect(pill.adjusted(0.7, 0.7, -0.7, -0.7), radius - 0.7, radius - 0.7)
        painter.setPen(QPen(QColor(255, 255, 255, 40 if active else 24), 1.0))
        painter.drawRoundedRect(pill.adjusted(2.1, 2.1, -2.1, -2.1), radius - 2.1, radius - 2.1)

        # ---- 4) conteúdo ------------------------------------------------------
        pad, left, gap_l, gap_r, right, tw = (
            m["pad"], m["left"], m["gap_l"], m["gap_r"], m["right"], m["tw"]
        )
        text = m["text"]
        x = pill.left() + pad
        text_left = x + left + gap_l

        if mode in self._ARROW_MODES:
            orb_d = 21.0
            self._draw_orb(painter, x + orb_d / 2.0, cy, orb_d, accent, mode, t)
            ax = text_left + tw + gap_r
            self._arrow_rect = QRectF(ax, cy - 11.0, right, 22.0)
            self._draw_arrow(painter, self._arrow_rect, accent, mode)
        elif mode == "listening":
            self._draw_bars(painter, x, cy, left, 18.0, t, accent, level, 5, True)
            self._draw_bars(painter, text_left + tw + gap_r, cy, right, 18.0, t + 0.9, accent, level, 5, True)
        elif mode == "thinking" or mode == "executing" or mode == "connecting":
            self._draw_spinner(painter, x + left / 2.0, cy, 7.2, t, accent, 1.0)
            self._draw_spinner(painter, text_left + tw + gap_r + right / 2.0, cy, 7.2, t, accent, -1.0)
        elif mode == "speaking":
            self._draw_bars(painter, x, cy, left, 15.0, t, accent, 0.75, 3, False)
            self._draw_wave(painter, text_left + tw + gap_r, cy, right, 6.2, t, accent)

        # texto
        painter.setFont(self._pill_font())
        if mode == "listening":
            text_color = QColor(214, 249, 255)
        elif mode in ("thinking", "executing", "connecting"):
            text_color = QColor(255, 242, 219)
        elif mode == "speaking":
            text_color = QColor(226, 255, 240)
        elif mode == "error":
            text_color = QColor(255, 226, 226)
        elif dim:
            text_color = QColor(203, 213, 225, 210)
        else:
            text_color = QColor(248, 250, 252)
        painter.setPen(text_color)
        painter.drawText(
            QRectF(text_left, pill.top(), tw + 4.0, pill.height()),
            Qt.AlignVCenter | Qt.AlignLeft,
            text,
        )
        painter.end()

    # ---- desenhos internos ---------------------------------------------------
    @staticmethod
    def _draw_orb(painter: QPainter, cx: float, cy: float, d: float, accent: tuple[int, int, int], mode: str, t: float) -> None:
        r = d / 2.0
        dim = mode in ("paused", "sleep")
        # halo
        halo_r = r * (2.0 + 0.12 * math.sin(t * 2.0)) if not dim else r * 1.6
        halo = QRadialGradient(cx, cy, halo_r)
        halo.setColorAt(0.0, _rgba(accent, 105 if not dim else 40))
        halo.setColorAt(0.65, _rgba(accent, 34 if not dim else 12))
        halo.setColorAt(1.0, _rgba(accent, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(halo))
        painter.drawEllipse(QPointF(cx, cy), halo_r, halo_r)
        # aro escuro
        painter.setBrush(QColor(6, 22, 36, 235))
        painter.drawEllipse(QPointF(cx, cy), r, r)
        # orbe com gradiente radial
        inner = QRadialGradient(cx - r * 0.28, cy - r * 0.32, r * 1.55)
        bright = _mix(accent, (255, 255, 255), 0.55 if not dim else 0.22)
        inner.setColorAt(0.0, _rgba(bright, 255))
        inner.setColorAt(0.48, _rgba(accent, 255))
        inner.setColorAt(1.0, _rgba(_darken(accent, 0.52), 255))
        painter.setBrush(QBrush(inner))
        painter.drawEllipse(QPointF(cx, cy), r - 2.1, r - 2.1)
        # reflexo especular
        painter.setBrush(QColor(255, 255, 255, 185 if not dim else 90))
        painter.drawEllipse(QPointF(cx - r * 0.30, cy - r * 0.36), r * 0.26, r * 0.19)

    def _draw_arrow(self, painter: QPainter, rect: QRectF, accent: tuple[int, int, int], mode: str) -> None:
        cx, cy = rect.center().x(), rect.center().y()
        s = 4.4
        if self.hud._expanded:
            points = [QPointF(cx + s * 0.55, cy - s), QPointF(cx - s * 0.65, cy), QPointF(cx + s * 0.55, cy + s)]
            color = QColor(170, 236, 252, 220) if mode == "standby" else QColor(148, 163, 184, 190)
            pen = QPen(color, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            painter.setBrush(Qt.NoBrush)
            painter.setPen(pen)
            path = QPainterPath()
            path.moveTo(points[0])
            path.lineTo(points[1])
            path.lineTo(points[2])
            painter.drawPath(path)
            return
        points = [QPointF(cx - s * 0.55, cy - s), QPointF(cx + s * 0.65, cy), QPointF(cx - s * 0.55, cy + s)]
        if mode == "standby":
            color = QColor(170, 236, 252, 235)
        elif mode == "error":
            color = _rgba(accent, 220)
        else:
            color = QColor(148, 163, 184, 190)
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawPolygon(QPolygonF(points))

    @staticmethod
    def _draw_bars(
        painter: QPainter,
        x: float,
        cy: float,
        width: float,
        max_h: float,
        t: float,
        accent: tuple[int, int, int],
        level: float,
        n: int,
        centered_env: bool,
    ) -> None:
        bar_w = 2.7
        if n <= 1:
            positions = [x + width - bar_w]
        else:
            gap = (width - n * bar_w) / (n - 1)
            positions = [x + i * (bar_w + gap) for i in range(n)]
        color = _rgba(_lighten(accent, 0.35), 238)
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        drive = max(0.0, min(1.0, level))
        for i in range(n):
            if centered_env and n > 1:
                env = 0.42 + 0.58 * math.sin(math.pi * (i + 0.5) / n)
                amp = (0.62 + 0.38 * drive) * (0.42 + 0.58 * (0.5 + 0.5 * math.sin(t * 8.2 + i * 1.35)))
            else:
                env = 1.0 - 0.25 * abs(i - (n - 1) / 2.0)
                amp = (0.28 + 0.72 * drive) * (0.42 + 0.58 * (0.5 + 0.5 * math.sin(t * 8.2 + i * 1.35)))
            hgt = max(3.4, max_h * env * amp)
            painter.drawRoundedRect(
                QRectF(positions[i], cy - hgt / 2.0, bar_w, hgt), bar_w / 2.0, bar_w / 2.0
            )

    @staticmethod
    def _draw_wave(
        painter: QPainter,
        x: float,
        cy: float,
        width: float,
        amp: float,
        t: float,
        accent: tuple[int, int, int],
    ) -> None:
        for phase, alpha, pen_w, scale in ((0.0, 235, 1.9, 1.0), (1.4, 110, 1.4, 0.72)):
            path = QPainterPath()
            steps = 30
            for i in range(steps + 1):
                u = i / steps
                env = math.sin(math.pi * u) ** 0.75
                xx = x + width * u
                yy = cy + math.sin(u * math.pi * 3.4 - t * 6.8 + phase) * amp * scale * env
                if i == 0:
                    path.moveTo(xx, yy)
                else:
                    path.lineTo(xx, yy)
            pen = QPen(_rgba(_lighten(accent, 0.45), alpha), pen_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(path)

    @staticmethod
    def _draw_spinner(
        painter: QPainter,
        cx: float,
        cy: float,
        r: float,
        t: float,
        accent: tuple[int, int, int],
        direction: float,
    ) -> None:
        rect = QRectF(cx - r, cy - r, 2.0 * r, 2.0 * r)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(_rgba(accent, 62), 2.1))
        painter.drawEllipse(rect)
        pen = QPen(_rgba(_lighten(accent, 0.28), 248), 2.3, Qt.SolidLine, Qt.RoundCap)
        painter.setPen(pen)
        start = -int((t * 300.0 * direction) % 360.0) * 16
        painter.drawArc(rect, start, 110 * 16)


# ------------------------------------------------------------------ HUD
class JarvisHUD(QWidget):
    def __init__(
        self,
        config,
        *,
        enable_audio: bool = True,
        smoke_seconds: float | None = None,
        demo: bool = False,
    ) -> None:
        super().__init__()
        self.config = config
        self.enable_audio = enable_audio
        self.smoke_seconds = smoke_seconds
        self.demo = demo or smoke_seconds is not None

        self._runtime = None
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._hotkeys = None
        self._tray: QSystemTrayIcon | None = None
        self._quitting = False
        self._refit_scheduled = False
        self._drag_offset = QPoint()

        self._state = "standby"
        self._muted = not bool(config.ui.listen_on_start)
        self._expanded = False
        self.phase = 0.0

        self._live_user = ""
        self._live_model = ""
        self._user_had_interim = False
        self._caption_role = ""
        self._entries: list[tuple[str, str, str]] = []
        self._tool_stack: list[str] = []

        self._signals = _Signals(self)
        self._signals.bus_event.connect(self._handle_event)
        self._signals.hotkey_mute.connect(self.on_toggle_mute)
        self._signals.hotkey_interrupt.connect(self.on_interrupt)
        self._signals.hotkey_hud.connect(self.on_toggle_visible)
        self._signals.hotkey_text.connect(self.show_text_input)

        self._build_ui()
        self._setup_tray()
        self._setup_timer()
        self._refresh()  # define a altura inicial antes de posicionar a janela
        self._load_position()

    # ================================================================ construção
    def _build_ui(self) -> None:
        # janela 100% transparente: só a pílula da ilha (e os detalhes quando expandidos) aparecem
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setWindowTitle("Jarvis")
        icon = _app_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(5)

        self._island = IslandWidget(self)
        root.addWidget(self._island, 0, Qt.AlignHCenter)

        self._caption = QLabel("", self)
        self._caption.setObjectName("caption")
        self._caption.setAlignment(Qt.AlignCenter)
        self._caption.setWordWrap(True)
        self._caption.setFixedWidth(286)
        self._caption.hide()
        root.addWidget(self._caption, 0, Qt.AlignHCenter)

        self._transcript = QLabel("", self)
        self._transcript.setObjectName("transcript")
        self._transcript.setWordWrap(True)
        self._transcript.setTextFormat(Qt.RichText)
        self._transcript.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self._transcript.setFixedWidth(286)
        self._transcript.hide()
        root.addWidget(self._transcript, 0, Qt.AlignHCenter)

        self._banner = QLabel("", self)
        self._banner.setObjectName("banner")
        self._banner.setWordWrap(True)
        self._banner.setAlignment(Qt.AlignCenter)
        self._banner.setFixedWidth(286)
        self._banner.hide()
        root.addWidget(self._banner, 0, Qt.AlignHCenter)

        self._input_row = QWidget(self)
        row = QHBoxLayout(self._input_row)
        row.setContentsMargins(10, 2, 10, 0)
        row.setSpacing(6)
        self._input = QLineEdit(self._input_row)
        self._input.setObjectName("textInput")
        self._input.setPlaceholderText("Digite para o Jarvis…")
        self._input.returnPressed.connect(self._submit_text)
        self._input.installEventFilter(self)
        self._send_btn = QPushButton("Enviar", self._input_row)
        self._send_btn.setObjectName("sendButton")
        self._send_btn.setCursor(Qt.PointingHandCursor)
        self._send_btn.setFocusPolicy(Qt.NoFocus)
        self._send_btn.clicked.connect(self._submit_text)
        row.addWidget(self._input, 1)
        row.addWidget(self._send_btn, 0)
        self._input_row.hide()
        root.addWidget(self._input_row)

        self.setStyleSheet(_STYLE)

    def _setup_timer(self) -> None:
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)

        self._banner_timer = QTimer(self)
        self._banner_timer.setSingleShot(True)
        self._banner_timer.timeout.connect(self._hide_banner)

    def _setup_tray(self) -> None:
        self._menu = QMenu()
        self._menu.setStyleSheet(_MENU_STYLE)
        self._act_toggle = self._menu.addAction("Mostrar / ocultar HUD", self.on_toggle_visible)
        self._act_mute = self._menu.addAction("Pausar escuta", self.on_toggle_mute)
        self._menu.addAction("Interromper fala", self.on_interrupt)
        self._menu.addAction("Digitar mensagem…", self.show_text_input)
        self._act_details = self._menu.addAction("Mostrar transcrição", self.toggle_expanded)
        self._act_details.setCheckable(True)
        self._menu.addSeparator()
        self._mic_menu = self._menu.addMenu("Microfone")
        self._out_menu = self._menu.addMenu("Saída de áudio")
        for submenu in (self._mic_menu, self._out_menu):
            submenu.setStyleSheet(_MENU_STYLE)
        self._menu.addSeparator()
        self._menu.addAction("Abrir Obsidian", self._open_obsidian)
        self._menu.addAction("Abrir pasta do cofre", self._open_vault_folder)
        self._menu.addAction("Configurações (jarvis.toml)", self._open_config)
        self._menu.addAction("Abrir registro (log)", self._open_log)
        self._menu.addSeparator()
        self._act_autostart = self._menu.addAction("Iniciar com o Windows", self._toggle_autostart)
        self._act_autostart.setCheckable(True)
        self._menu.addSeparator()
        self._menu.addAction("Sair", self.quit_jarvis)
        self._menu.aboutToShow.connect(self._sync_menu)

        self._tray = QSystemTrayIcon(_app_icon(), self)
        self._tray.setToolTip("Jarvis")
        self._tray.setContextMenu(self._menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

        try:
            from ..shortcuts import is_autostart_enabled
        except Exception:
            is_autostart_enabled = lambda: False
        self._act_autostart.setChecked(is_autostart_enabled())

    def _sync_menu(self) -> None:
        self._act_mute.setText("Retomar escuta" if self._muted else "Pausar escuta")
        self._act_details.setChecked(self._expanded)
        self._act_details.setText("Ocultar transcrição" if self._expanded else "Mostrar transcrição")
        try:
            from ..shortcuts import is_autostart_enabled

            self._act_autostart.setChecked(is_autostart_enabled())
        except Exception:
            self._act_autostart.setChecked(False)
        self._populate_audio_menus()

    @staticmethod
    def _norm_device(text: str) -> str:
        import unicodedata

        raw = unicodedata.normalize("NFKD", str(text or ""))
        return "".join(ch for ch in raw if not unicodedata.combining(ch)).lower().strip()

    def _populate_audio_menus(self) -> None:
        self._mic_menu.clear()
        self._out_menu.clear()
        try:
            from ..voice.audio_io import unique_device_names

            names = unique_device_names()
        except Exception as exc:
            for menu in (self._mic_menu, self._out_menu):
                menu.addAction(f"(áudio indisponível: {exc})").setEnabled(False)
            return
        self._fill_device_menu(self._mic_menu, names.get("inputs", []), self.config.voice.input_device, "input")
        self._fill_device_menu(self._out_menu, names.get("outputs", []), self.config.voice.output_device, "output")

    def _fill_device_menu(self, menu, names: list[str], current: str, kind: str) -> None:
        selected = self._norm_device(current)
        default = menu.addAction("Padrão do Windows")
        default.setCheckable(True)
        default.setChecked(not selected)
        default.triggered.connect(lambda _checked=False: self._change_audio_device(kind, ""))
        if names:
            menu.addSeparator()
        for name in names:
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(selected == self._norm_device(name))
            action.triggered.connect(lambda _checked=False, n=name: self._change_audio_device(kind, n))

    def _change_audio_device(self, kind: str, name: str) -> None:
        value = str(name or "").strip()
        label = "Microfone" if kind == "input" else "Saída de áudio"
        if self._runtime is None or self.demo:
            if kind == "input":
                self.config.voice.input_device = value
            else:
                self.config.voice.output_device = value
            self._show_banner(f"{label}: {value or 'padrão do Windows'}", "info", 2500)
            return
        coro = self._runtime.set_input_device(value) if kind == "input" else self._runtime.set_output_device(value)
        self._submit(coro)

    def toggle_expanded(self) -> None:
        """Mostra/oculta a legenda ao vivo e o histórico (seta, menu ou atalho)."""
        self._expanded = not self._expanded
        self._render_transcript()
        self._refresh()

    # ================================================================ estado
    @property
    def display_state(self) -> str:
        if self._muted and self._state != "error":
            return "paused"
        return self._state if self._state in STATE_COLORS else "standby"

    def _status_text(self) -> str:
        if self._tool_stack and not self._muted:
            return TOOL_LABELS.get(self._tool_stack[-1], "Executando...")
        return STATE_LABELS.get(self.display_state, "Jarvis")

    def _sync_texts(self) -> None:
        if self._tray is not None:
            self._tray.setToolTip(f"Jarvis — {self._status_text()}")

    def _details_visible(self) -> bool:
        return (
            self._expanded
            or not self._caption.isHidden()
            or not self._banner.isHidden()
            or not self._input_row.isHidden()
        )

    def _refresh(self) -> None:
        """Recalcula tamanho da janela (pílula compacta ou com detalhes) mantendo o centro/base."""
        self._sync_texts()
        self._island.sync_size()
        island_w = self._island.width()
        self._transcript.setVisible(self._expanded and bool(self._entries))
        target_w = 300 if self._details_visible() else island_w
        self._apply_width(target_w)
        self._apply_height(self._compute_height())
        if not self._refit_scheduled:
            self._refit_scheduled = True
            QTimer.singleShot(0, self._deferred_refit)

    def _compute_height(self) -> int:
        layout = self.layout()
        if layout is None:
            return self.height()
        layout.activate()
        margins = layout.contentsMargins()
        width = max(100, self.width() - margins.left() - margins.right())
        try:
            needed = layout.totalHeightForWidth(width)
        except Exception:
            needed = None
        if not needed or needed <= 0:
            needed = layout.sizeHint().height()
        return max(1, int(needed))

    def _apply_width(self, target: int) -> None:
        if target == self.width() or target <= 0:
            return
        if self.isVisible():
            center_x = self.x() + self.width() / 2.0
            self.setFixedWidth(target)
            self.move(int(round(center_x - target / 2.0)), self.y())
            self._keep_on_screen()
        else:
            self.setFixedWidth(target)

    def _apply_height(self, target: int) -> None:
        if target == self.height() or target <= 0:
            return
        if self.isVisible():
            bottom = self.y() + self.height()
            self.setFixedHeight(target)
            self.move(self.x(), bottom - target)
            self._keep_on_screen()
        else:
            self.setFixedHeight(target)

    def _deferred_refit(self) -> None:
        self._refit_scheduled = False
        self._apply_height(self._compute_height())

    def _load_initial_state(self) -> None:
        if self.demo:
            self._start_demo()
            return
        self._start_runtime()
        self._start_hotkeys()

    # ================================================================ timer / pintura
    def _tick(self) -> None:
        self.phase += 0.033
        # nível do microfone: alimenta a animação da ilha (só ouvindo ativamente)
        level = 0.0
        try:
            brain = getattr(self._runtime, "brain", None) if self._runtime else None
            if (
                brain is not None
                and self.display_state == "listening"
                and not self._muted
                and getattr(brain, "mic_level", None) is not None
            ):
                level = float(getattr(brain, "mic_level", 0.0) or 0.0)
        except Exception:
            level = 0.0
        self._island.set_audio_level(level)
        if self.isVisible():
            self._island.step()

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self.show_context_menu(event.globalPos())

    def show_context_menu(self, global_pos: QPoint) -> None:
        self._sync_menu()
        self._menu.popup(global_pos)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self._input and event.type() == QEvent.KeyPress and event.key() == Qt.Key_Escape:
            self.hide_text_input()
            return True
        return super().eventFilter(watched, event)

    # ================================================================ posição
    def _load_position(self) -> None:
        x = y = None
        try:
            path = self.config.ui_state_file
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8"))
                x = int(data["x"])
                if "bottom" in data:
                    # a HUD cresce para cima: guardamos a borda inferior para a posição não "pular"
                    y = int(data["bottom"]) - self.height() + 1
                else:
                    y = int(data["y"])
        except Exception:
            x = y = None
        if x is not None and y is not None and self._position_ok(QPoint(x, y)):
            self.move(x, y)
            self._keep_on_screen()
            return
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self.move(geo.right() - self.width() - 24 + 1, geo.bottom() - self.height() - 20 + 1)

    def _position_ok(self, top_left: QPoint) -> bool:
        anchor = top_left + QPoint(80, 60)
        for screen in QApplication.screens():
            if screen.availableGeometry().contains(anchor):
                return True
        return False

    def _keep_on_screen(self) -> None:
        """Garante que a janela inteira caiba na área útil da tela mais próxima."""
        center = QPoint(self.x() + self.width() // 2, self.y() + self.height() // 2)
        screen = QApplication.screenAt(center) or QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        nx = min(max(self.x(), geo.left()), geo.right() - self.width() + 1)
        ny = min(max(self.y(), geo.top()), geo.bottom() - self.height() + 1)
        if nx != self.x() or ny != self.y():
            self.move(nx, ny)

    def save_position(self) -> None:
        try:
            path = self.config.ui_state_file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps({"x": self.x(), "y": self.y(), "bottom": self.y() + self.height()}),
                encoding="utf-8",
            )
        except Exception:
            log.debug("não consegui salvar a posição da HUD", exc_info=True)

    # ================================================================ legendas / transcrição
    def _refresh_caption(self) -> None:
        if self._caption_role == "model":
            text, label = self._live_model.strip(), "Jarvis"
        elif self._caption_role == "user":
            text, label = self._live_user.strip(), "Você"
        else:
            text, label = "", ""
        if self._caption_role == "model" and not text:
            text, label = self._live_user.strip(), "Você"
        if text:
            if len(text) > 420:
                text = "…" + text[-420:]
            self._caption.setText(f"{label}: {text}")
            self._fit_label(self._caption)
            self._caption.show()
        else:
            self._caption.hide()
            self._caption.clear()
            self._caption.setMinimumHeight(0)
        self._refresh()

    @staticmethod
    def _fit_label(label: QLabel, width: int = 286) -> None:
        """Reserva a altura completa de um QLabel com quebra de linha."""
        label.setMinimumHeight(0)
        try:
            needed = label.heightForWidth(width)
        except Exception:
            needed = -1
        if needed and needed > 0:
            label.setMinimumHeight(int(needed) + 4)

    def _add_entry(self, label: str, text: str, kind: str) -> None:
        text = " ".join(str(text or "").split())
        if not text:
            return
        self._entries.append((label, text, kind))
        self._entries = self._entries[-3:]
        self._render_transcript()

    def _render_transcript(self) -> None:
        if not self._entries:
            self._transcript.hide()
            self._transcript.clear()
            return
        visible = self._expanded
        colors = {"user": "#67e8f9", "model": "#c4b5fd", "reminder": "#fcd34d"}
        rows = []
        for label, text, kind in self._entries[-3:]:
            body = html.escape(text)
            if len(body) > 460:
                body = body[:460] + "…"
            rows.append(
                f'<span style="color:{colors.get(kind, "#e2e8f0")}; font-weight:600;">{html.escape(label)}</span> '
                f'<span style="color:#e2e8f0;">{body}</span>'
            )
        self._transcript.setText("<br>".join(rows))
        self._fit_label(self._transcript)
        self._transcript.setVisible(visible)

    def _show_banner(self, text: str, kind: str = "error", ms: int = 8000) -> None:
        text = str(text or "").strip()
        if not text:
            return
        self._banner.setText(text)
        self._fit_label(self._banner)
        self._banner.setProperty("kind", kind)
        self._banner.style().unpolish(self._banner)
        self._banner.style().polish(self._banner)
        self._banner.show()
        self._banner_timer.start(ms)
        self._refresh()

    def _hide_banner(self) -> None:
        if self._banner.isVisible() or self._banner.text():
            self._banner.hide()
            self._banner.clear()
            self._banner.setMinimumHeight(0)
            self._refresh()

    # ================================================================ eventos do núcleo
    def _handle_event(self, event: dict) -> None:
        if not isinstance(event, dict):
            return
        etype = str(event.get("type", ""))
        try:
            if etype == "state":
                new_state = str(event.get("state") or "standby")
                if new_state != self._state:
                    self._state = new_state
                    if new_state in ("listening", "standby", "connecting", "error", "thinking", "sleep"):
                        self._live_user = ""
                        self._live_model = ""
                        self._user_had_interim = False
                        if new_state != "listening":
                            self._caption_role = ""
                        self._refresh_caption()
                    else:
                        self._refresh()
            elif etype == "transcript":
                role = str(event.get("role", "model"))
                text = str(event.get("text") or "")
                if not text:
                    return
                if role == "user":
                    if event.get("interim"):
                        self._live_user = text
                        self._user_had_interim = True
                    else:
                        if self._user_had_interim:
                            self._live_user = ""
                            self._user_had_interim = False
                        self._live_user += text
                    self._caption_role = "user"
                else:
                    self._live_model += text
                    self._caption_role = "model"
                self._refresh_caption()
            elif etype == "transcript_commit":
                role = str(event.get("role", "model"))
                text = str(event.get("text") or "")
                if role == "user":
                    self._live_user = ""
                    self._user_had_interim = False
                    if self._caption_role == "user":
                        self._caption_role = ""
                    self._add_entry("Você", text, "user")
                else:
                    self._live_model = ""
                    if self._caption_role == "model":
                        self._caption_role = ""
                    self._add_entry("Jarvis", text, "model")
                self._refresh_caption()
            elif etype == "interrupted":
                self._live_model = ""
                if self._caption_role == "model":
                    self._caption_role = ""
                self._refresh_caption()
            elif etype == "turn_complete":
                if not self._live_model and self._caption_role == "model":
                    self._caption_role = ""
                    self._refresh_caption()
            elif etype == "tool_started":
                self._tool_stack.append(str(event.get("name", "")))
                self._refresh()
            elif etype == "tool_finished":
                name = str(event.get("name", ""))
                if name in self._tool_stack:
                    self._tool_stack.remove(name)
                elif self._tool_stack:
                    self._tool_stack.pop()
                self._refresh()
            elif etype == "tool_pending":
                self._tool_stack = []
                self._refresh()
            elif etype == "error":
                self._show_banner(str(event.get("message") or "Erro"), "error", 9000)
            elif etype == "warning":
                self._show_banner(str(event.get("message") or ""), "warning", 8000)
            elif etype == "info":
                self._show_banner(str(event.get("message") or ""), "info", 5000)
            elif etype == "session_started":
                self._tool_stack = []
                self._hide_banner()
            elif etype == "mute_changed":
                self._muted = bool(event.get("muted"))
                if self._muted:
                    self._live_model = ""
                    self._caption_role = ""
                    self._tool_stack = []
                    self._refresh_caption()
                self._refresh()
            elif etype == "runtime_started":
                self._muted = bool(event.get("muted", self._muted))
                self._refresh()
            elif etype == "reminder_due":
                text = str(event.get("text") or "")
                self._add_entry("⏰", text, "reminder")
                if self._tray is not None and text:
                    self._tray.showMessage("Jarvis", text, QSystemTrayIcon.Information, 9000)
                self._refresh()
            elif etype == "agent_due":
                name = str(event.get("name") or "agente")
                self._show_banner(f"Agente «{name}» trabalhando em segundo plano…", "info", 6000)
            elif etype == "wake":
                self._show_banner("Ouvindo, senhor.", "info", 3000)
            elif etype == "runtime_stopped":
                self._state = "standby"
                self._muted = True
                self._refresh()
        except Exception:
            log.exception("erro ao tratar evento %s na HUD", etype)

    def _on_bus_event(self, event: dict) -> None:
        """Chamado na thread do runtime; repassa para a thread do Qt com segurança."""
        self._signals.bus_event.emit(event)

    # ================================================================ ações do usuário
    def on_orb_clicked(self) -> None:
        self.on_toggle_mute()

    def on_toggle_mute(self) -> None:
        if self.demo:
            self._muted = not self._muted
            self._state = "standby" if self._muted else "listening"
            self._refresh_caption()
            self._refresh()
            return
        if self._runtime is None:
            self._show_banner("O Jarvis ainda está iniciando…", "warning", 2500)
            return
        self._muted = not self._muted
        self._refresh()
        self._submit(self._runtime.toggle_mute())

    def on_interrupt(self) -> None:
        if self.demo:
            self._live_model = ""
            self._caption_role = ""
            self._refresh_caption()
            return
        if self._runtime is not None:
            self._submit(self._runtime.interrupt())

    def _force_foreground(self) -> None:
        """Traz a HUD para frente e tenta obter o foco do teclado (Windows)."""
        try:
            self.raise_()
            self.activateWindow()
            if sys.platform != "win32":
                return
            import ctypes

            user32 = ctypes.windll.user32
            hwnd = int(self.winId())
            if user32.GetForegroundWindow() == hwnd:
                return
            user32.ShowWindow(hwnd, 5)  # SW_SHOW
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            user32.keybd_event(0x12, 0, 0, 0)  # ALT down
            user32.keybd_event(0x12, 0, 2, 0)  # ALT up
            user32.SetForegroundWindow(hwnd)
        except Exception:
            log.debug("não consegui trazer a HUD para frente", exc_info=True)

    def on_toggle_visible(self) -> None:
        if self.isVisible():
            self.save_position()
            self.hide()
        else:
            self.show()
            self.raise_()
            self.activateWindow()
            self._refresh()

    def show_text_input(self) -> None:
        if not self.isVisible():
            self.show()
        self._input_row.show()
        self._refresh()
        self._force_foreground()
        self._input.setFocus(Qt.OtherFocusReason)
        self._input.selectAll()

    def hide_text_input(self) -> None:
        self._input.clear()
        if self._input_row.isVisible():
            self._input_row.hide()
            self._refresh()

    def _submit_text(self) -> None:
        text = self._input.text().strip()
        if not text:
            return
        self._input.clear()
        self.hide_text_input()
        if self.demo:
            self._add_entry("Você", text, "user")
            self._add_entry("Jarvis", "(modo demonstração — sem sessão Live)", "model")
            self._refresh()
            return
        if self._runtime is None:
            self._show_banner("O Jarvis ainda está iniciando…", "warning", 2500)
            return
        self._submit(self._runtime.send_text(text))

    # ================================================================ menu / integrações
    def _open_obsidian(self) -> None:
        try:
            from ..obsidian import open_vault

            open_vault(self.config.vault_dir)
        except Exception as exc:
            self._show_banner(f"Não consegui abrir o Obsidian: {exc}", "warning", 5000)

    def _open_vault_folder(self) -> None:
        try:
            os.startfile(str(self.config.vault_dir))  # type: ignore[attr-defined]
        except Exception as exc:
            self._show_banner(f"Não consegui abrir a pasta do cofre: {exc}", "warning", 5000)

    def _open_config(self) -> None:
        try:
            from ..config import CONFIG_FILE

            os.startfile(str(CONFIG_FILE))  # type: ignore[attr-defined]
        except Exception as exc:
            self._show_banner(f"Não consegui abrir a configuração: {exc}", "warning", 5000)

    def _open_log(self) -> None:
        log_file = self.config.log_dir / "jarvis.log"
        if not log_file.exists():
            self._show_banner("Ainda não há registro de log.", "info", 3000)
            return
        try:
            os.startfile(str(log_file))  # type: ignore[attr-defined]
        except Exception as exc:
            self._show_banner(f"Não consegui abrir o log: {exc}", "warning", 5000)

    def _toggle_autostart(self) -> None:
        try:
            from ..shortcuts import is_autostart_enabled, set_autostart

            target = not is_autostart_enabled()
            ok = set_autostart(target)
            self._sync_menu()
            if ok:
                self._show_banner(
                    "O Jarvis vai iniciar com o Windows." if target else "Inicialização automática desativada.",
                    "info",
                    4000,
                )
            else:
                self._show_banner("Não consegui alterar a inicialização automática.", "warning", 5000)
        except Exception as exc:
            self._show_banner(f"Erro ao configurar a inicialização: {exc}", "warning", 5000)

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.on_toggle_visible()

    def quit_jarvis(self) -> None:
        self.save_position()
        self._shutdown()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    # ================================================================ runtime (thread asyncio)
    def _submit(self, coro) -> None:
        loop = self._loop
        if loop is None or not loop.is_running():
            try:
                coro.close()
            except Exception:
                pass
            self._show_banner("O Jarvis ainda está iniciando…", "warning", 2500)
            return

        future = asyncio.run_coroutine_threadsafe(coro, loop)

        def _done(fut) -> None:
            try:
                fut.result()
            except Exception:
                log.exception("falha em comando enviado ao núcleo")

        future.add_done_callback(_done)

    def _start_runtime(self) -> None:
        from ..core.runtime import JarvisRuntime

        self._runtime = JarvisRuntime(self.config, enable_audio=self.enable_audio)
        self._runtime.bus.subscribe("*", self._on_bus_event)
        self._thread = threading.Thread(target=self._runtime_thread, name="jarvis-runtime", daemon=True)
        self._thread.start()

    def _runtime_thread(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        runtime = self._runtime
        try:
            loop.run_until_complete(runtime.start())
            loop.run_forever()
        except Exception as exc:
            log.exception("núcleo do Jarvis falhou")
            self._signals.bus_event.emit({"type": "error", "message": f"Falha no núcleo do Jarvis: {exc}"})
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                log.debug("erro ao encerrar o loop do runtime", exc_info=True)
            loop.close()
            self._loop = None

    def _shutdown(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        try:
            self.save_position()
        except Exception:
            pass
        if self._hotkeys is not None:
            try:
                self._hotkeys.stop()
            except Exception:
                pass
            self._hotkeys = None
        if self._tray is not None:
            try:
                self._tray.hide()
            except Exception:
                pass
        loop, runtime, thread = self._loop, self._runtime, self._thread
        if loop is not None and runtime is not None and loop.is_running():

            async def _stop() -> None:
                try:
                    await runtime.stop()
                except Exception:
                    log.exception("erro ao encerrar o runtime")
                finally:
                    loop.call_soon(loop.stop)

            try:
                asyncio.run_coroutine_threadsafe(_stop(), loop)
            except Exception:
                log.debug("não consegui agendar o encerramento do runtime", exc_info=True)
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=5.0)

    def closeEvent(self, event) -> None:  # noqa: N802
        self.save_position()
        super().closeEvent(event)

    # ================================================================ atalhos globais
    def _start_hotkeys(self) -> None:
        try:
            from pynput import keyboard
        except Exception as exc:
            log.warning("pynput indisponível: %s", exc)
            return
        ui = self.config.ui
        mapping: dict[str, object] = {}
        for combo, signal in (
            (ui.hotkey_toggle_mute, self._signals.hotkey_mute),
            (ui.hotkey_interrupt, self._signals.hotkey_interrupt),
            (ui.hotkey_toggle_hud, self._signals.hotkey_hud),
            (ui.hotkey_text_input, self._signals.hotkey_text),
        ):
            combo = (combo or "").strip()
            if combo and combo not in mapping:
                mapping[combo] = signal.emit
        if not mapping:
            return
        try:
            listener = keyboard.GlobalHotKeys(mapping)
            listener.daemon = True
            listener.start()
            self._hotkeys = listener
            log.info("atalhos globais ativos: %s", ", ".join(mapping))
        except Exception as exc:
            log.warning("não consegui registrar os atalhos globais: %s", exc)
            self._show_banner(f"Atalhos globais indisponíveis: {exc}", "warning", 6000)
            self._hotkeys = None

    # ================================================================ demonstração (smoke)
    def _start_demo(self) -> None:
        script = [
            (250, {"type": "state", "state": "connecting"}),
            (900, {"type": "state", "state": "listening"}),
            (1000, {"type": "transcript", "role": "user", "text": "Que horas são?"}),
            (1400, {"type": "transcript_commit", "role": "user", "text": "Que horas são?"}),
            (1500, {"type": "state", "state": "thinking"}),
            (1900, {"type": "state", "state": "speaking"}),
            (1950, {"type": "transcript", "role": "model", "text": "São "}),
            (2150, {"type": "transcript", "role": "model", "text": "duas e meia da tarde, senhor."}),
            (2400, {"type": "transcript_commit", "role": "model", "text": "São duas e meia da tarde, senhor."}),
            (2450, {"type": "turn_complete"}),
            (2700, {"type": "state", "state": "listening"}),
            (3000, {"type": "tool_started", "name": "open_app", "args": {"name": "notepad"}}),
            (3800, {"type": "tool_finished", "name": "open_app", "status": "ok", "summary": "Bloco de Notas aberto"}),
            (4300, {"type": "reminder_due", "text": "Lembrete: beber água", "kind": "reminder"}),
            (5200, {"type": "error", "source": "demo", "message": "Sem conexão com o Gemini. Verifique sua internet."}),
            (6800, {"type": "session_started"}),
            (7000, {"type": "state", "state": "sleep"}),
        ]
        for delay, payload in script:
            QTimer.singleShot(delay, lambda p=payload: self._handle_event(p))


# ====================================================================== entrypoint
def run_hud(
    config,
    *,
    smoke_seconds: float | None = None,
    demo: bool = False,
    enable_audio: bool = True,
) -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("Jarvis")
    app.setQuitOnLastWindowClosed(True)
    app.setFont(QFont("Segoe UI", 10))
    icon = _app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)

    hud = JarvisHUD(config, enable_audio=enable_audio, smoke_seconds=smoke_seconds, demo=demo)
    app.aboutToQuit.connect(hud._shutdown)
    hud.show()
    hud.raise_()
    hud.activateWindow()
    QTimer.singleShot(0, hud._load_initial_state)
    if smoke_seconds is not None:
        ms = max(300, int(smoke_seconds * 1000))
        QTimer.singleShot(ms, hud.close)
        QTimer.singleShot(ms + 150, app.quit)
    return int(app.exec())
