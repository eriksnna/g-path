"""janela principal: liga a interface ao modo de processo, ao modelo e à reprodução."""
from __future__ import annotations


import sys
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QProcess, QPropertyAnimation, QSettings, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QIcon
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QLayout,
    QMainWindow, QMessageBox, QPushButton, QScrollArea, QSplitter, QStackedWidget, QVBoxLayout,
    QWidget,
)

import config
from config import APP_TITLE, ICON_PATH, WINDOW_SIZE
from core.dialect import dialect_label, process_codes_label
from core.document import Document
from core.file_safety import UnsafeFileError
from core.i18n import tr
from core.layers import depth_levels
from core.lexer import Issue, clean_line
from core.modes import apply_mode, mode_display_name
from core.parser import parse_gcode
from core.profile_store import load_profiles, save_profiles
from core.recent_files import RecentFiles
from core.stats import compute_stats
from core.timeline import TimelineMarks, build_marks
from core.toolpath import Snapshot, Toolpath
from ui.corner_overlay import CornerOverlay
from ui.dialect_suggestion import DialectSuggestion
from ui.dro import DroOverlay
from ui.file_watcher import FileWatcher
from ui.gcode_editor import GCodeEditor
from ui.gizmo import ViewGizmo
from ui.issues_panel import IssuesPanel
from ui.layer_controls import LayerControls
from ui.menu_bar import MenuHandlers, build_menu_bar
from ui.mode_controls import ModeControls
from ui.player_bar import PlayerBar
from ui.playback_controller import PlaybackController
from ui.settings_dialog import SettingsDialog
from ui.start_panel import StartPanel
from ui.stats_panel import StatsPanel
from ui.suggestion_banner import SuggestionBanner
from ui.theme import DARK_QSS, SPACE_LG, SPACE_MD
from ui.viewport import VIEW_SHORTCUTS, ToolpathView
from ui.widgets import ElidingLabel, vsep

def _gcode_filter() -> str:
    patterns = " ".join(f"*{ext}" for ext in config.GCODE_EXTENSIONS)
    return f"G-code ({patterns});;{tr('file_filter_all')} (*)"

class MainWindow(QMainWindow):

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.resize(*WINDOW_SIZE)
        self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.setStyleSheet(DARK_QSS)
        self.setAcceptDrops(True) # arrastar e soltar

        self._doc = Document()

        self._toolpath: Toolpath | None = None
        self._marks = TimelineMarks()
        self._issues: list[Issue] = []
        self._source_lines: list[str] = []
        self._playback = PlaybackController(self)
        self._restarting = False
        self._editor_collapsed = False

        # recarrega quando outro programa regrava o arquivo aberto
        self._file_watcher = FileWatcher(self)
        self._file_watcher.changed.connect(self._on_file_changed_on_disk)
    
        self._profiles, _active_name = load_profiles()
        self._profile = next((p for p in self._profiles if p.name == _active_name), self._profiles[0])

        self._file_label = ElidingLabel(tr("file_no_file"))
        self._file_label.setObjectName("fileLabel")
        self._profile_label = QLabel()
        self._profile_label.setObjectName("profileLabel")
        self._update_profile_label()
        self._mode_controls = ModeControls()
        self._mode_controls.set_mode(self._profile.mode_key)
        self._editor_toggle = QPushButton(tr("editor_toggle"))
        self._editor_toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._editor_toggle.setObjectName("editorToggle")
        self._editor_toggle.setCheckable(True)
        self._layer_controls = LayerControls()
        self._viewport = ToolpathView()
        self._dro = DroOverlay(self._viewport)
        self._layer_overlay = CornerOverlay(self._viewport, self._layer_controls)
        self._gizmo = ViewGizmo(self._viewport)
        self._banner = SuggestionBanner()
        self._editor = GCodeEditor()
        self._editor.setVisible(False)
        self._stats_panel = StatsPanel()
        self._mode_controls.place_bead_panel(self._stats_panel.inputs_layout)
        self._issues_panel = IssuesPanel()
        self._player = PlayerBar()

        self._start_panel = StartPanel()
        self._stack = QStackedWidget()

        self._settings = QSettings(str(config.WINDOW_STATE_FILE), QSettings.Format.IniFormat)

        self._recent = RecentFiles(self._settings)

        self._dialect_suggestion = DialectSuggestion(self._banner, self._settings)

        self._build_layout()
        build_menu_bar(self, MenuHandlers(
            new=self._start_blank,
            open=self.choose_and_open,
            open_recent=self.load_file,
            recent_files=self._recent.existing,
            save=lambda: self._save(self._editor.text()),
            save_as=lambda: self._save_as(self._editor.text()),
            export_image=self._export_image,
            close_project=self._reset_to_start,
            quit=self.close,
            apply=lambda: self._apply_edit(self._editor.text()),
            toggle_comment=self._editor.toggle_comment,
            find=self._show_editor_find,
            settings=self._open_settings,
        ))
        self.menuBar().setVisible(False)
        self._connect_signals()
        self._player.set_speed(self._playback.speed)
        self._player.set_enabled(False)
        self._layer_controls.set_levels([])
        self._restore_window_state()
        self._viewport.setFocus()

    # --- montagem ---

    def _build_layout(self) -> None:
        central = QWidget()
        central.setObjectName("central")
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)

        header = QHBoxLayout()
        header.setSpacing(SPACE_MD)
        header.addWidget(self._file_label, 1)
        header.addWidget(self._profile_label)
        header.addWidget(vsep())
        header.addWidget(self._mode_controls)
        header.addWidget(vsep())
        header.addWidget(self._editor_toggle)

        stats_scroll = QScrollArea()
        stats_scroll.setWidgetResizable(True)
        stats_scroll.setFrameShape(QFrame.Shape.NoFrame)
        stats_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        stats_scroll.setWidget(self._stats_panel)

        side = QSplitter(Qt.Orientation.Vertical)
        side.addWidget(stats_scroll)
        side.addWidget(self._issues_panel)
        side.setStretchFactor(0, 1)
        side.setStretchFactor(1, 1)
        side.setChildrenCollapsible(True)

        side.setSizes([420, 220])
        self._issues_panel.setMinimumHeight(160)

        self._viewport.setMinimumSize(280, 180)
        main_area = self._main_area = QSplitter(Qt.Orientation.Vertical)
        main_area.addWidget(self._viewport)
        main_area.addWidget(self._editor)
        main_area.setStretchFactor(0, 1)
        main_area.setStretchFactor(1, 0)
        main_area.setChildrenCollapsible(True)
        main_area.splitterMoved.connect(self._on_main_splitter_moved)

        body = QSplitter(Qt.Orientation.Horizontal)
        body.addWidget(main_area)
        body.addWidget(side)
        body.setStretchFactor(0, 1)
        body.setSizes([760, 320])
        body.setChildrenCollapsible(True)

        self._header_widget = QWidget()
        self._header_widget.setLayout(header)
        self._header_widget.setVisible(False)
        self._player.setVisible(False)

        workspace = QWidget()
        workspace_layout = QVBoxLayout(workspace)
        workspace_layout.setContentsMargins(SPACE_LG, SPACE_LG, SPACE_LG, SPACE_LG)
        workspace_layout.setSpacing(SPACE_MD)
        workspace_layout.addWidget(self._header_widget)
        workspace_layout.addWidget(self._banner)
        workspace_layout.addWidget(body, 1)
        workspace_layout.addWidget(self._player)

        self._stack.addWidget(self._start_panel)
        self._stack.addWidget(workspace)
        self._stack.setCurrentWidget(self._start_panel)

        root.addWidget(self._stack, 1)
        self.setCentralWidget(central)

    def _reset_to_start(self) -> None:
        """fecha o projeto atual e volta à tela inicial, esquecendo o último arquivo lembrado."""
        if not self._confirm_discard_changes():
            return
        self._doc.close()
        self._file_watcher.watch(None)
        self._recent.forget_last()
        self._file_label.setText(tr("file_no_file"))
        self._editor.set_text("")
        self._show_empty()
        self._header_widget.setVisible(False)
        self._player.setVisible(False)
        self.menuBar().setVisible(False)
        self._refresh_start_recent()
        self._stack.setCurrentIndex(0)
        self._fade_in_current_page()

    def _enter_workspace(self) -> None:
        """sai da tela inicial: mostra cabeçalho, área de trabalho e barra de reprodução."""
        self._header_widget.setVisible(True)
        self._player.setVisible(True)
        self.menuBar().setVisible(True)
        self._stack.setCurrentIndex(1)
        self._fade_in_current_page()

    def _fade_in_current_page(self) -> None:
        page = self._stack.currentWidget()
        effect = QGraphicsOpacityEffect(page)
        page.setGraphicsEffect(effect)
        animation = QPropertyAnimation(effect, b"opacity", self)
        animation.setDuration(180)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.finished.connect(lambda: page.setGraphicsEffect(None))
        animation.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
        self._page_fade = animation  # mantém viva até terminar

    def _restore_window_state(self) -> None:
        """restaura a geometria da janela e reabre o último arquivo, se ele ainda existir."""
        geometry = self._settings.value("window/geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        last_file = self._recent.last_file()
        if last_file is not None:
            self.load_file(last_file)

    def _connect_signals(self) -> None:
        self._mode_controls.changed.connect(self._on_mode_changed)
        self._editor_toggle.toggled.connect(self._on_editor_toggled)    
        self._editor.save_requested.connect(self._save)
        self._editor.save_as_requested.connect(self._save_as)
        self._editor.apply_requested.connect(self._apply_edit)
        self._gizmo.view_requested.connect(self._viewport.set_preset_view)

        self._playback.changed.connect(self._refresh)
        p = self._player
        p.play_clicked.connect(self._playback.toggle)
        p.start_clicked.connect(self._playback.go_to_start)
        p.end_clicked.connect(self._playback.go_to_end)
        p.step_clicked.connect(self._step)
        p.scrub_started.connect(self._playback.pause)
        p.scrubbed.connect(self._playback.scrub)
        p.speed_changed.connect(self._change_speed)

        c = self._layer_controls
        c.filter_changed.connect(self._viewport.set_layer_filter)
        c.depth_coloring_toggled.connect(self._viewport.set_depth_coloring)

        self._issues_panel.issue_selected.connect(self._go_to_issue)
        self._issues_panel.issue_selected.connect(self._editor.goto_line)
        self._banner.accepted.connect(self._use_dialect)

        self._start_panel.open_requested.connect(self.choose_and_open)
        self._start_panel.blank_requested.connect(self._start_blank)

        self._start_panel.recent_requested.connect(lambda path: self.load_file(Path(path)))
        self._start_panel.settings_requested.connect(self._open_settings)
        self._refresh_start_recent()

        self._editor_status_timer = QTimer(self)
        self._editor_status_timer.setInterval(300)
        self._editor_status_timer.timeout.connect(self._update_title)
        self._editor_status_timer.start()

    # --- carregamento ---

    def choose_and_open(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, tr("dialog_open_title"), "", _gcode_filter())
        if path:
            self.load_file(Path(path))

    def _open_settings(self) -> None:
        """abre a tela de ajustes (perfis: modo, dialeto e limites)."""
        dialog = SettingsDialog(self, profiles=self._profiles, active_profile=self._profile)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return  # cancelado: os perfis continuam como estavam
        self._profiles = dialog.profiles()
        self._profile = dialog.current_profile()
        save_profiles(self._profiles, self._profile.name)
        self._mode_controls.set_mode(self._profile.mode_key)
        self._update_profile_label()
        self._reload()

        if dialog.restart_wanted:
            self._restart()

    def _restart(self) -> None:
        """fecha e abre o programa de novo (aplica a troca de idioma). o último arquivo reabre sozinho."""
        if not self._confirm_discard_changes():
            return
        self._settings.setValue("window/geometry", self.saveGeometry())
        self._settings.sync()
        arguments = sys.argv[1:] if getattr(sys, "frozen", False) else sys.argv
        QProcess.startDetached(sys.executable, arguments)
        self._restarting = True
        QApplication.quit()

    def _update_profile_label(self) -> None:
        name = tr("profile_label").format(name=self._profile.name)
        self._profile_label.setText(f"{name}  ·  {dialect_label(self._profile.dialect_key)}")
        self._profile_label.setToolTip(tr("profile_dialect_tooltip").format(
            codes=process_codes_label(self._profile.dialect)))

    def _use_dialect(self, key: str) -> None:
        """troca o dialeto do perfil ativo pelo sugerido e reinterpreta o programa."""
        self._profile.dialect_key = key
        save_profiles(self._profiles, self._profile.name)
        self._update_profile_label()
        self._reload()

    def _on_mode_changed(self) -> None:
        """o usuário trocou o modo (ou um parâmetro de cordão) na tela principal."""
        mode = self._mode_controls.current_mode()
        self._profile.mode_key = mode.key
        save_profiles(self._profiles, self._profile.name)
        self._reload()

    def _start_blank(self) -> None:
        """começa um programa vazio direto no editor, sem arquivo de origem."""
        if not self._confirm_discard_changes():
            return
        self._doc.new_blank()
        self._file_watcher.watch(None)
        self._recent.forget_last()
        self._file_label.setText(tr("file_new_unsaved"))
        self._editor.set_text("")
        self._editor_toggle.setChecked(True)
        self._enter_workspace()
        self._show_empty(status=tr("status_program_new"))

    def _refresh_start_recent(self) -> None:
        self._start_panel.set_recent(self._recent.existing())

    def load_file(self, path: Path) -> None:
        if not self._confirm_discard_changes():
            return
        try:
            self._doc.open(path)
        except UnsafeFileError as err:
            self._show_open_error(tr("status_file_rejected").format(err=err))
            return
        except OSError as err:
            self._show_open_error(tr("status_open_error").format(err=err))
            return
        self._file_watcher.watch(path)
        self._file_label.setText(path.name, str(path))
        self._recent.opened(path)
        self._editor.set_text(self._doc.text)
        self._enter_workspace()
        self._reload()

    def _show_open_error(self, message: str) -> None:
        """na tela inicial a barra de status está oculta, então o erro vai num diálogo."""
        self._player.set_status(message)
        QMessageBox.warning(self, tr("open_error_title"), message)

    def _on_file_changed_on_disk(self) -> None:
        path = self._doc.path
        if path is None or not path.exists():
            return
        self._file_watcher.watch(path)  # quem regrava por substituição faz o monitor soltar o arquivo
        new_version = self._doc.changed_on_disk()
        if new_version is None:
            return
        if self._has_unsaved_changes():
            answer = QMessageBox.question(
                self, tr("disk_change_title"), tr("disk_change_text"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._doc.take_disk_version(*new_version)
        self._editor.set_text(self._doc.text)
        self._reload()
        self._player.set_status(tr("status_reloaded_from_disk"))

    def _confirm_discard_changes(self) -> bool:
        """pergunta antes de descartar edições não salvas. True se pode prosseguir."""
        if not self._has_unsaved_changes():
            return True
        answer = QMessageBox.question(
            self, tr("confirm_discard_title"),
            tr("confirm_discard_text"),
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        return answer == QMessageBox.StandardButton.Discard

    def _apply_edit(self, text: str) -> None:
        """o usuário editou o G-code no painel e pediu para reinterpretar."""
        self._doc.apply(text)
        self._editor.mark_applied()
        self._reload()

    def _save(self, text: str) -> None:
        """salva no arquivo aberto; sem arquivo de origem, pede um caminho novo."""
        if self._doc.path is None:
            self._save_as(text)
            return
        self._save_to(self._doc.path, text)

    def _save_as(self, text: str) -> None:
        """sempre pergunta o caminho, mesmo que já exista um arquivo aberto."""
        path_str, _ = QFileDialog.getSaveFileName(self, tr("dialog_save_title"), "", _gcode_filter())
        if not path_str:
            return
        path = Path(path_str)
        if self._save_to(path, text):
            self._file_watcher.watch(path)
            self._file_label.setText(path.name, str(path))
            self._recent.opened(path)  # o arquivo novo entra nos recentes e reabre ao iniciar

    def _export_image(self) -> None:
        """salva a vista 3D como está na tela (sem o DRO e o gizmo)."""
        suggested = self._doc.path.with_suffix(".png") if self._doc.path else Path("g-path.png")
        path_str, _ = QFileDialog.getSaveFileName(
            self, tr("dialog_export_image_title"), str(suggested), "PNG (*.png)"
        )
        if not path_str:
            return
        path = Path(path_str).with_suffix(".png")
        if not self._viewport.grabFramebuffer().save(str(path), "PNG"):
            QMessageBox.warning(self, tr("save_error_title"), tr("export_image_error_text").format(path=path))
            return
        self._player.set_status(tr("status_saved_at").format(path=path))

    def _save_to(self, path: Path, text: str) -> bool:
        try:
            self._doc.save(text, path)
        except OSError as err:
            QMessageBox.warning(self, tr("save_error_title"), tr("save_error_text").format(err=err))
            return False
        self._editor.mark_applied()
        self._reload()
        self._player.set_status(tr("status_saved_at").format(path=path))
        return True

    def _has_unsaved_changes(self) -> bool:
        return self._doc.has_unsaved_changes(self._editor.is_modified())

    def _update_title(self) -> None:
        mark = "* " if self._has_unsaved_changes() else ""
        self.setWindowTitle(f"{mark}{APP_TITLE}")

    def _reload(self) -> None:
        """reinterpreta o texto atual com o modo e o dialeto escolhidos."""
        text = self._doc.text
        if text is None:
            return
        self._playback.pause()

        mode = self._mode_controls.current_mode()
        dialect = self._profile.dialect
        limits = self._profile.limits
        result = parse_gcode(
            text, default_feed=self._profile.default_feed,
            dialect=dialect, limits=limits, arc_step_deg=self._profile.arc_step_deg,
        )
        moves = apply_mode(result.moves, mode)

        self._source_lines = text.splitlines()
        toolpath = (Toolpath(moves, rapid_feed=self._profile.rapid_feed, min_feed=self._profile.min_feed)
                    if moves else None)
        issues = [*result.issues, *mode.validate(moves)]
        if toolpath is not None:
            issues += mode.validate_toolpath(toolpath)
        self._issues = sorted(issues, key=lambda i: i.line)
        self._issues_panel.show_issues(self._issues)
        self._dialect_suggestion.update(text, self._doc.path, self._profile.dialect_key, self._profile.dialect)

        if toolpath is None:
            status = (tr("status_no_moves_see_issues").format(count=len(self._issues))
                      if self._issues else None)
            self._show_empty(status=status, clear_issues=False)
            return

        levels = depth_levels(toolpath)
        self._toolpath = toolpath
        self._layer_controls.set_levels(levels)
        self._viewport.show_toolpath(toolpath, levels)
        self._viewport.set_show_torch(mode.key == "deposicao")
        self._stats_panel.show_program(compute_stats(toolpath, result.commands))
        self._stats_panel.set_summary_labels(mode.summary_labels)
        self._stats_panel.show_mode(mode_display_name(mode.key), mode.cards(toolpath))
        self._player.set_enabled(True)
        self._marks = build_marks(toolpath, levels, self._issues)
        self._playback.load(toolpath, self._marks)
        self._player.set_marks(self._marks)
        self._player.set_status("")
        self._refresh()

    def _show_empty(self, status: str | None = None, clear_issues: bool = True) -> None:
        status = status if status is not None else tr("status_no_moves")
        self._toolpath = None
        self._viewport.clear()
        self._dro.hide()
        self._stats_panel.clear()
        self._layer_controls.set_levels([])
        if clear_issues:
            self._issues = []
            self._issues_panel.show_issues(self._issues)
            self._banner.hide()
        self._player.set_enabled(False)
        self._player.set_status(status, timeout_ms=0)
        self._editor.set_running_line(None)

    # --- validação ---

    def _go_to_issue(self, line: int) -> None:
        self._editor_toggle.setChecked(True)
        if 1 <= line <= len(self._source_lines):
            self._issues_panel.show_source(line, self._source_lines[line - 1].strip())

        if self._toolpath is None:
            return
        t = self._toolpath.time_at_line(line)
        if t is None:
            self._player.set_status(tr("status_no_moves_from_line").format(line=line))
            return

        self._playback.seek(t)

    # --- ações de reprodução ---

    def _step(self, direction: int) -> None:
        """pula um movimento; com Shift, uma camada inteira."""
        by_layer = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
        self._playback.step(direction, by_layer)

    def _change_speed(self, value: float) -> None:
        self._playback.set_speed(value)
        self._player.set_speed(self._playback.speed)

    # --- sincronização da tela com o estado ---

    def _refresh(self) -> None:
        if self._toolpath is None:
            return

        pb = self._playback
        snapshot = self._toolpath.snapshot(pb.elapsed)
        self._viewport.render(snapshot)
        self._player.set_progress(pb.progress, pb.elapsed)
        self._player.set_playing(pb.playing)
        self._update_position_chips(snapshot)
        index = min(snapshot.done, self._toolpath.count - 1)
        self._dro.show_state(snapshot.head, float(self._toolpath.feeds[index]), snapshot.active)
        self._update_running_line(snapshot)

    def _update_running_line(self, snapshot: Snapshot) -> None:
        """destaca no editor a linha de origem do movimento atualmente em execução."""
        if not self._editor.isVisible():
            return
        if self._toolpath is None or self._toolpath.count == 0:
            self._editor.set_running_line(None)
            return
        index = min(max(snapshot.done, 0), self._toolpath.count - 1)
        self._editor.set_running_line(int(self._toolpath.lines[index]))

    def _update_position_chips(self, snapshot: Snapshot) -> None:
        index = min(snapshot.done, self._toolpath.count - 1)
        line = int(self._toolpath.lines[index])
        raw = self._source_lines[line - 1] if 1 <= line <= len(self._source_lines) else ""
        self._player.set_position(
            line, clean_line(raw) or raw.strip(),
            self._marks.layer_at(self._playback.elapsed), len(self._marks.layer_starts),
            snapshot.active,
        )
    
    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._restarting and self._has_unsaved_changes() and not self._confirm_discard_changes():
            event.ignore()
            return
        self._settings.setValue("window/geometry", self.saveGeometry())
        event.accept()

    def keyPressEvent(self, event) -> None:
        """atalhos de reprodução e de vista. só chegam aqui quando o editor não está com o foco."""
        view = VIEW_SHORTCUTS.get(event.key())
        if view is not None and not event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier:
            self._viewport.set_preset_view(view)
            event.accept()
            return
        actions = {
            Qt.Key.Key_Space: self._playback.toggle,
            Qt.Key.Key_Left: lambda: self._step(-1),
            Qt.Key.Key_Right: lambda: self._step(1),
            Qt.Key.Key_Home: self._playback.go_to_start,
            Qt.Key.Key_End: self._playback.go_to_end,
        }
        action = actions.get(event.key())
        if action is None or self._toolpath is None:
            super().keyPressEvent(event)
            return
        action()
        event.accept()

    def dragEnterEvent(self, event) -> None:
        if self._dropped_gcode_path(event.mimeData()) is not None:
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        path = self._dropped_gcode_path(event.mimeData())
        if path is not None:
            self.load_file(path)
            event.acceptProposedAction()

    @staticmethod
    def _dropped_gcode_path(mime) -> Path | None:
        if not mime.hasUrls():
            return None
        for url in mime.urls():
            if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in config.GCODE_EXTENSIONS:
                return Path(url.toLocalFile())
        return None

    def _show_editor_find(self) -> None:
        self._editor_toggle.setChecked(True)
        self._editor.show_find()

    def _on_main_splitter_moved(self, _position: int, _index: int) -> None:
        """recolher o editor arrastando a alça equivale a desligar o botão Editor."""
        if self._editor_toggle.isChecked() and self._main_area.sizes()[1] == 0:
            self._editor_collapsed = True
            self._editor_toggle.setChecked(False)

    def _on_editor_toggled(self, visible: bool) -> None:
        self._editor.setVisible(visible)
        if visible and self._editor_collapsed:
            self._editor_collapsed = False
            height = self._main_area.height()
            self._main_area.setSizes([height - height // 3, height // 3])
        self._player.set_chips_allowed(not visible)
        if visible and self._toolpath is not None:
            self._update_running_line(self._toolpath.snapshot(self._playback.elapsed))