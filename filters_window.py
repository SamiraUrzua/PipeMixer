import copy
import re
import time

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QDoubleSpinBox, QFormLayout, QFrame, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton, QScrollArea,
                               QSlider, QSplitter, QVBoxLayout, QWidget)

import filters
from peak_meter import PeakMeter
from spectrum_analyzer import SpectrumAnalyzer
from store import MAXIMUM_NAME_LENGTH

STEPS = 1000
FILTER_LIST_WIDTH = 320
NUMBER_FIELD_WIDTH = 110
METER_PANE_HEIGHT = 260
SECTION_GAP = 8
UNDO_LIMIT = 200
EDIT_MERGE_SECONDS = 1
SHOWN_IGNORED_LINES = 10
SELECTION_COLOR = "#343a63"
SELECTION_PADDING = 3
DRAG_SCROLL_MARGIN = 40


class SettingsPanel(QWidget):
    """The settings of a filter, where dragging over the rows selects them to copy as text."""

    def __init__(self, scroll_area, read_text, paste_settings, reset_settings):
        super().__init__()
        self.scroll_area = scroll_area
        self.read_text = read_text
        self.paste_settings = paste_settings
        self.reset_settings = reset_settings
        self.row_widgets = []
        self.anchor_row = 0
        self.dragged_row = 0
        self.rows_before_drag = set()
        self.selected_rows = set()
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

    def row_at(self, vertical_position):
        distances = [abs(widget.geometry().center().y() - vertical_position) for widget in self.row_widgets]
        return distances.index(min(distances))

    def select_rows(self, rows):
        self.selected_rows = rows
        self.update()

    def select_all(self):
        self.select_rows(set(range(len(self.row_widgets))))

    def copy_selected(self):
        title, *setting_lines = self.read_text().split("\n")
        selected_lines = [setting_lines[row] for row in sorted(self.selected_rows)]
        if len(selected_lines) == len(setting_lines):
            selected_lines.insert(0, title)
        if self.selected_rows:
            QApplication.clipboard().setText("\n".join(selected_lines))

    def rows_from_anchor(self, row):
        return set(range(min(self.anchor_row, row), max(self.anchor_row, row) + 1))

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or not self.row_widgets:
            return

        row = self.dragged_row = self.row_at(event.position().y())
        self.rows_before_drag = set()
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.select_rows(self.rows_from_anchor(row))
            return

        self.anchor_row = row
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.rows_before_drag = self.selected_rows
            self.select_rows(self.selected_rows ^ {row})
        else:
            self.select_rows({row})

    def mouseDoubleClickEvent(self, event):
        self.mousePressEvent(event)
        is_plain_click = event.button() == Qt.MouseButton.LeftButton and not event.modifiers()
        if is_plain_click and self.row_widgets:
            self.reset_settings(self.selected_rows)

    def mouseMoveEvent(self, event):
        if not event.buttons() & Qt.MouseButton.LeftButton or not self.row_widgets:
            return

        position = event.position().toPoint()
        self.scroll_area.ensureVisible(position.x(), position.y(), 0, DRAG_SCROLL_MARGIN)
        row = self.row_at(position.y())
        if row != self.dragged_row:
            self.dragged_row = row
            self.select_rows(self.rows_before_drag | self.rows_from_anchor(row))

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_selected()
        elif event.matches(QKeySequence.StandardKey.Paste):
            self.paste_settings()
        elif event.matches(QKeySequence.StandardKey.SelectAll):
            self.select_all()
        else:
            super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        if self.row_widgets and self.row_at(event.pos().y()) not in self.selected_rows:
            self.anchor_row = self.row_at(event.pos().y())
            self.select_rows({self.anchor_row})
        menu = QMenu(self)
        menu.addAction("Copy", self.copy_selected).setEnabled(bool(self.selected_rows))
        menu.addAction("Paste", self.paste_settings)
        menu.addAction("Reset to default", lambda: self.reset_settings(self.selected_rows)).setEnabled(
            bool(self.selected_rows)
        )
        menu.addAction("Select all", self.select_all)
        menu.exec(event.globalPos())
        menu.deleteLater()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        for row in self.selected_rows:
            row_area = self.row_widgets[row].geometry()
            painter.fillRect(
                0, row_area.top() - SELECTION_PADDING, self.width(), row_area.height() + 2 * SELECTION_PADDING,
                QColor(SELECTION_COLOR),
            )


class FiltersWindow(QWidget):
    current = None

    @classmethod
    def open_for(cls, manager, item_id, manage_filters):
        """Only one filters window at a time."""
        if cls.current is not None and cls.current.item_id != item_id:
            cls.current.close()
        if cls.current is None:
            cls.current = cls(manager, item_id, manage_filters)
        cls.current.setWindowState(cls.current.windowState() & ~Qt.WindowState.WindowMinimized)
        cls.current.show()
        cls.current.raise_()
        cls.current.activateWindow()

    def __init__(self, manager, item_id, manage_filters):
        # A normal window rather than a dialog, so the window manager can minimize and maximize it
        super().__init__()
        self.setObjectName("secondaryWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self).activated.connect(self.close)
        self.manager, self.item_id = manager, item_id
        self.filter_controller = manager.filter_controller
        item = manager.store.items[item_id]
        self.chain = item.setdefault("filters", [])
        self.undo_chains, self.redo_chains = self.filter_controller.histories.setdefault(item_id, ([], []))
        self.last_edit_key = None
        self.last_edit_at = 0
        self.setWindowTitle(f"Filters: {item['display_name']}")
        self.resize(*(manager.store.data["filters_window_size"] or (1100, 640)))

        self.filter_list = QListWidget()
        self.filter_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.filter_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        add_button, remove_button = QPushButton("+ Add"), QPushButton("Remove")
        add_button.setProperty("role", "primary")
        self.add_menu = QMenu(self)
        self.add_menu.aboutToShow.connect(self.fill_add_menu)
        add_button.setMenu(self.add_menu)
        remove_button.clicked.connect(self.remove_filter)
        list_buttons = QHBoxLayout()
        list_buttons.addWidget(add_button)
        list_buttons.addWidget(remove_button)
        self.filter_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.filter_list.customContextMenuRequested.connect(self.show_filter_menu)
        for standard_key, handler in (
            (QKeySequence.StandardKey.Copy, self.copy_filters),
            (QKeySequence.StandardKey.Paste, self.paste_filters),
            (Qt.Key.Key_F2, self.rename_filter),
            (Qt.Key.Key_Delete, self.remove_filter),
        ):
            shortcut = QShortcut(QKeySequence(standard_key), self.filter_list)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(handler)
        self.undo_button, self.redo_button = QPushButton("Undo"), QPushButton("Redo")
        history_buttons = QHBoxLayout()
        for button, standard_key, handler in (
            (self.undo_button, QKeySequence.StandardKey.Undo, self.undo),
            (self.redo_button, QKeySequence.StandardKey.Redo, self.redo),
        ):
            key_sequence = QKeySequence(standard_key)
            button.setToolTip(key_sequence.toString(QKeySequence.SequenceFormat.NativeText))
            button.clicked.connect(handler)
            QShortcut(key_sequence, self).activated.connect(handler)
            history_buttons.addWidget(button)
        self.update_history_buttons()
        self.toggle_all_button = QPushButton()
        self.toggle_all_button.clicked.connect(self.toggle_all_filters)
        manage_button = QPushButton("Manage filters\u2026")
        manage_button.clicked.connect(manage_filters)
        list_panel = QWidget()
        list_panel.setFixedWidth(FILTER_LIST_WIDTH)
        list_layout = QVBoxLayout(list_panel)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.addWidget(self.filter_list)
        list_layout.addLayout(list_buttons)
        list_layout.addLayout(history_buttons)
        list_layout.addWidget(self.toggle_all_button)
        list_layout.addWidget(manage_button)

        self.settings_layout = QVBoxLayout()
        self.control_fields = {}
        self.values_field = None
        settings_pane = QFrame()
        settings_pane.setObjectName("section")
        settings_pane_layout = QHBoxLayout(settings_pane)
        settings_pane_layout.addWidget(list_panel)
        settings_pane_layout.addLayout(self.settings_layout, 1)

        meter_pane = QFrame()
        meter_pane.setObjectName("section")
        meter_layout = QVBoxLayout(meter_pane)
        self.meter_label = QLabel()
        self.meter = PeakMeter(manager)
        self.spectrum = SpectrumAnalyzer(manager)
        meter_layout.addWidget(self.meter_label)
        meter_layout.addWidget(self.meter)
        meter_layout.addWidget(self.spectrum, 1)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.addWidget(settings_pane)
        self.splitter.addWidget(meter_pane)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(SECTION_GAP)  # The gap between the sections is what you drag
        self.splitter.setStretchFactor(0, 1)  # Resizing the window changes the upper part
        self.splitter.setStretchFactor(1, 0)
        meter_height = manager.store.data["filters_meter_height"] or METER_PANE_HEIGHT
        upper_height = self.height() - meter_height - SECTION_GAP
        self.splitter.setSizes([max(upper_height, 1), meter_height])
        self.splitter.splitterMoved.connect(self.remember_meter_height)
        layout = QVBoxLayout(self)
        layout.addWidget(self.splitter)

        self.fill()
        self.filter_list.currentRowChanged.connect(self.show_settings)
        self.filter_list.itemChanged.connect(self.toggle_filter)
        self.filter_list.model().rowsMoved.connect(self.reorder_filters, Qt.ConnectionType.QueuedConnection)
        manager.changed.connect(self.update_meter)
        self.filter_controller.failed.connect(self.show_failure)
        self.filter_controller.values_changed.connect(self.show_current_values)
        self.update_meter()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # A maximized size is not saved, so the next window opens at the last normal size
        if self.isVisible() and not (self.isMaximized() or self.isFullScreen()):
            self.manager.store.set_setting("filters_window_size", [self.width(), self.height()])

    def remember_meter_height(self):
        # Saved on drag only, so a small window squeezing the pane does not overwrite the choice
        self.manager.store.set_setting("filters_meter_height", self.splitter.sizes()[1])

    def fill_add_menu(self):
        self.add_menu.clear()
        enabled_kinds = self.manager.store.data["enabled_filters"]
        for kind, (title, _) in list(filters.FILTERS.items()):
            if kind in enabled_kinds and filters.is_installed(kind) and filters.builtin_available(kind):
                self.add_menu.addAction(title, lambda kind=kind: self.add_filter(kind))

    def fill(self, selected_row=0):
        with QSignalBlocker(self.filter_list):
            self.filter_list.clear()
            for entry in self.chain:
                list_item = QListWidgetItem(f"\u2630  {filters.filter_title(entry)}")
                list_item.setToolTip(filters.filter_definition(entry["type"])[0])
                list_item.setData(Qt.ItemDataRole.UserRole, entry["id"])
                list_item.setFlags(list_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                list_item.setCheckState(Qt.CheckState.Checked if entry["enabled"] else Qt.CheckState.Unchecked)
                self.filter_list.addItem(list_item)
            self.filter_list.setCurrentRow(min(selected_row, len(self.chain) - 1))
        self.show_settings(self.filter_list.currentRow())

    def reload_chain(self, selected_row):
        self.chain = self.manager.store.items[self.item_id]["filters"]
        self.fill(selected_row)
        self.update_meter()

    def remember_change(self, edit_key=None, is_dragging=False):
        now = time.monotonic()
        continues_edit = (
            edit_key is not None
            and edit_key == self.last_edit_key
            and (is_dragging or now - self.last_edit_at < EDIT_MERGE_SECONDS)
        )
        self.last_edit_key, self.last_edit_at = edit_key, now
        if not continues_edit:
            self.undo_chains.append(copy.deepcopy(self.manager.store.items[self.item_id]["filters"]))
            del self.undo_chains[:-UNDO_LIMIT]
            self.redo_chains.clear()
            self.update_history_buttons()

    def end_edit(self):
        self.last_edit_key = None

    def update_history_buttons(self):
        self.undo_button.setEnabled(bool(self.undo_chains))
        self.redo_button.setEnabled(bool(self.redo_chains))

    def undo(self):
        self.restore_chain(self.undo_chains, self.redo_chains)

    def redo(self):
        self.restore_chain(self.redo_chains, self.undo_chains)

    def restore_chain(self, available_chains, opposite_chains):
        for number_field, *_ in list(self.control_fields.values()):
            number_field.interpretText()
        if self.values_field is not None:
            self.values_field.setModified(False)
        self.end_edit()
        if not available_chains:
            return

        current_chain = copy.deepcopy(self.manager.store.items[self.item_id]["filters"])
        restored_chain = available_chains.pop()
        opposite_chains.append(current_chain)
        self.update_history_buttons()

        current_row = self.filter_list.currentRow()
        changed_rows = [row for row, entry in enumerate(restored_chain) if entry not in current_chain]
        selected_row = current_row if current_row in changed_rows or not changed_rows else changed_rows[0]
        current_states, restored_states = (
            [(entry["id"], entry["enabled"], entry.get("name")) for entry in chain] for chain in (current_chain, restored_chain)
        )
        self.filter_controller.set_filters(self.item_id, restored_chain)
        if selected_row == current_row and restored_states == current_states:
            self.chain = restored_chain
            self.show_current_values()
        else:
            self.reload_chain(max(selected_row, 0))

    def toggle_all_filters(self):
        self.remember_change()
        self.filter_controller.toggle_all_filters(self.item_id)
        self.reload_chain(self.filter_list.currentRow())

    def eventFilter(self, watched, event):
        is_typing_values = watched is self.values_field and watched.isModified()
        if not is_typing_values and event.type() == QEvent.Type.ShortcutOverride and (
            event.matches(QKeySequence.StandardKey.Undo) or event.matches(QKeySequence.StandardKey.Redo)
        ):
            event.ignore()
            return True
        return super().eventFilter(watched, event)

    def add_filter(self, kind):
        self.remember_change()
        self.filter_controller.add_filter(self.item_id, kind)
        self.reload_chain(len(self.manager.store.items[self.item_id]["filters"]) - 1)

    def selected_rows(self):
        rows = sorted(self.filter_list.row(list_item) for list_item in self.filter_list.selectedItems())
        return rows or [row for row in [self.filter_list.currentRow()] if row >= 0]

    def show_filter_menu(self, position):
        menu = QMenu(self)
        has_selection = bool(self.selected_rows())
        menu.addAction("Copy", self.copy_filters).setEnabled(has_selection)
        menu.addAction("Paste", self.paste_filters)
        menu.addAction("Select all", self.filter_list.selectAll).setEnabled(has_selection)
        menu.addSeparator()
        menu.addAction("Rename\u2026", self.rename_filter).setEnabled(has_selection)
        menu.addAction("Remove", self.remove_filter).setEnabled(has_selection)
        menu.exec(self.filter_list.viewport().mapToGlobal(position))
        menu.deleteLater()

    def rename_filter(self):
        row = self.filter_list.currentRow()
        if row < 0:
            return

        entry = self.chain[row]
        original_title, _ = filters.filter_definition(entry["type"])
        name, accepted = QInputDialog.getText(
            self, "Rename filter", f"Name for {original_title}\nLeave it empty to use the original name",
            text=filters.filter_title(entry),
        )
        name = name.strip()[:MAXIMUM_NAME_LENGTH]
        if name == original_title:
            name = ""
        if accepted and name != entry.get("name", ""):
            self.remember_change()
            self.filter_controller.rename_filter(self.item_id, entry["id"], name)
            self.reload_chain(row)

    def copy_filters(self):
        text = filters.filters_to_text([self.chain[row] for row in self.selected_rows()])
        if text:
            QApplication.clipboard().setText(text)

    def paste_filters(self):
        entries, ignored_lines = filters.filters_from_text(QApplication.clipboard().text())
        if not entries:
            QMessageBox.information(self, "Paste filters", "There are no filters you can use in the copied text.")
            return

        position = self.filter_list.currentRow() + 1
        self.remember_change()
        self.filter_controller.insert_filters(self.item_id, position, entries)
        self.reload_chain(position)
        self.show_ignored_lines(ignored_lines)

    def paste_settings(self):
        """Changes only the settings that are in the copied text."""
        kind = self.chain[self.filter_list.currentRow()]["type"]
        entries, ignored_lines = filters.filters_from_text(QApplication.clipboard().text(), kind)
        values = next((entry["values"] for entry in entries if entry["type"] == kind and entry["values"]), None)
        if values is None:
            filter_title, _ = filters.filter_definition(kind)
            QMessageBox.information(self, "Paste settings", f"The copied text has no settings of {filter_title}.")
            return

        self.change_values(values)
        self.show_ignored_lines(ignored_lines)

    def show_ignored_lines(self, ignored_lines):
        if not ignored_lines:
            return
        shown_lines = ignored_lines[:SHOWN_IGNORED_LINES]
        if len(ignored_lines) > len(shown_lines):
            shown_lines.append(f"and {len(ignored_lines) - len(shown_lines)} more")
        QMessageBox.information(
            self, "Paste", "The rest was pasted, but these lines were ignored:\n\n" + "\n".join(shown_lines)
        )

    def confirm_losing_settings(self, rows, title, question):
        """Asks only when a filter has settings that differ from the defaults."""
        filter_titles = []
        has_changed_settings = False
        for row in rows:
            entry = self.chain[row]
            _, controls = filters.filter_definition(entry["type"])
            filter_titles.append(filters.filter_title(entry))
            default_values = {control.name: control.default for control in controls}
            if any(value != default_values.get(control_name) for control_name, value in entry["values"].items()):
                has_changed_settings = True
        if not has_changed_settings:
            return True
        message = f"{question.format(', '.join(filter_titles))}\n\nThe current settings will be lost."
        return QMessageBox.question(self, title, message) == QMessageBox.StandardButton.Yes

    def remove_filter(self):
        rows = self.selected_rows()
        if rows and self.confirm_losing_settings(rows, "Remove filters", "Remove {}?"):
            self.remember_change()
            self.filter_controller.remove_filters(self.item_id, [self.chain[row]["id"] for row in rows])
            self.reload_chain(rows[0])

    def toggle_filter(self, list_item):
        self.remember_change()
        self.filter_controller.set_filter_enabled(
            self.item_id, list_item.data(Qt.ItemDataRole.UserRole), list_item.checkState() == Qt.CheckState.Checked
        )
        self.reload_chain(self.filter_list.row(list_item))

    def reorder_filters(self):
        ordered_ids = [
            self.filter_list.item(row).data(Qt.ItemDataRole.UserRole) for row in range(self.filter_list.count())
        ]
        if ordered_ids != [entry["id"] for entry in self.manager.store.items[self.item_id]["filters"]]:
            self.remember_change()
        self.filter_controller.reorder_filters(self.item_id, ordered_ids)
        self.reload_chain(self.filter_list.currentRow())

    def update_values_field(self):
        if self.values_field is None or self.values_field.isModified():
            return
        values = self.chain[self.filter_list.currentRow()]["values"]
        text = ", ".join(
            filters.number_text(values.get(control.name, control.default) * scale)
            for _, _, scale, control in self.control_fields.values()
        )
        if text != self.values_field.text():
            self.values_field.setText(text)
            self.values_field.setCursorPosition(0)

    def reset_settings(self, setting_rows):
        values = self.chain[self.filter_list.currentRow()]["values"]
        controls = [control for _, _, _, control in self.control_fields.values()]
        default_values = {
            controls[setting_row].name: controls[setting_row].default
            for setting_row in setting_rows
            if values.get(controls[setting_row].name, controls[setting_row].default) != controls[setting_row].default
        }
        if default_values:
            self.change_values(default_values)

    def change_values(self, values):
        self.values_field.setModified(False)
        self.remember_change()
        for control_name, value in values.items():
            self.filter_controller.set_filter_value(
                self.item_id, self.filter_list.currentRow(), control_name, value
            )
        self.show_current_values()

    def apply_values(self):
        if not self.values_field.isModified():
            return

        text = self.values_field.text().strip("[](){} ")
        spaced_numbers = [number.strip(",").replace(",", ".") for number in re.split(r"[;\s]+", text)]
        numbers = None
        for number_texts in (spaced_numbers, re.split(r"[,;\s]+", text)):
            number_texts = [number for number in number_texts if number]
            is_complete = len(number_texts) == len(self.control_fields)
            if is_complete and all(re.fullmatch(r"[-+]?\d+(?:\.\d+)?", number) for number in number_texts):
                numbers = [float(number) for number in number_texts]
                break
        if numbers is None:
            QMessageBox.warning(
                self, "Edit all at once", f"This filter needs {len(self.control_fields)} numbers, like 1.2, 0.5, 1000"
            )
            return

        self.change_values({
            control.name: min(max(round(number / scale, 7), control.minimum), control.maximum)
            for number, (_, _, scale, control) in zip(numbers, self.control_fields.values())
        })

    def show_settings(self, row):
        self.control_fields = {}
        self.values_field = None
        while self.settings_layout.count():
            previous_panel = self.settings_layout.takeAt(0).widget()
            previous_panel.hide()
            previous_panel.deleteLater()
        if row < 0:
            return

        entry = self.chain[row]
        if entry["type"] not in filters.FILTERS:
            missing_label = QLabel("The plugin of this filter is not installed.")
            missing_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.settings_layout.addWidget(missing_label)
            return

        scroll_area = QScrollArea()
        panel = SettingsPanel(
            scroll_area, lambda: filters.filters_to_text([self.chain[row]]), self.paste_settings, self.reset_settings
        )
        form = QFormLayout(panel)
        self.values_field = QLineEdit()
        self.values_field.setToolTip("The numbers of all the settings below, in the same order\nChange or paste them and press Enter")
        self.values_field.installEventFilter(self)
        self.values_field.returnPressed.connect(self.apply_values)
        form.addRow("Edit all at once", self.values_field)
        for control in filters.FILTERS[entry["type"]][1]:
            scale, decimals = filters.display_format(entry["type"], control)
            current_value = entry["values"].get(control.name, control.default)
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
            slider.setRange(0, STEPS)
            slider.setValue(
                round((current_value - control.minimum) / (control.maximum - control.minimum) * STEPS)
            )
            number_field = QDoubleSpinBox()
            number_field.setDecimals(decimals)
            number_field.setRange(control.minimum * scale, control.maximum * scale)
            number_field.setSingleStep(10 ** -decimals)
            number_field.setValue(current_value * scale)
            number_field.setKeyboardTracking(False)
            number_field.setFixedWidth(NUMBER_FIELD_WIDTH)
            number_field.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            def slider_moved(position, control=control, scale=scale, number_field=number_field):
                value = control.minimum + (control.maximum - control.minimum) * position / STEPS
                number_field.setValue(value * scale)

            def number_changed(displayed_value, control=control, scale=scale, slider=slider):
                value = round(displayed_value / scale, 7)
                with QSignalBlocker(slider):
                    slider.setValue(round((value - control.minimum) / (control.maximum - control.minimum) * STEPS))
                self.remember_change((entry["id"], control.name), slider.isSliderDown())
                self.filter_controller.set_filter_value(self.item_id, row, control.name, value)
                self.update_values_field()

            number_field.installEventFilter(self)
            slider.sliderPressed.connect(self.end_edit)
            slider.valueChanged.connect(slider_moved)
            number_field.valueChanged.connect(number_changed)
            reset_setting_button = QPushButton("\u21ba")
            reset_setting_button.setProperty("role", "icon")
            reset_setting_button.setAccessibleName(f"Reset {control.label}")
            reset_setting_button.setToolTip("Reset to default")
            reset_setting_button.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
            reset_setting_button.clicked.connect(
                lambda _, setting_row=len(self.control_fields): self.reset_settings({setting_row})
            )
            self.control_fields[control.name] = (number_field, slider, scale, control)
            control_row = QHBoxLayout()
            control_row.addWidget(number_field)
            control_row.addWidget(slider, 1)
            control_row.addWidget(reset_setting_button)
            form.addRow(control.label, control_row)
        panel.row_widgets = [number_field for number_field, *_ in self.control_fields.values()]
        self.update_values_field()
        reset_button = QPushButton("Reset defaults")
        reset_button.clicked.connect(lambda: self.reset_filter(row))
        form.addRow(reset_button)
        scroll_area.setWidgetResizable(True)
        scroll_area.setWidget(panel)
        self.settings_layout.addWidget(scroll_area)

    def reset_filter(self, row):
        if self.confirm_losing_settings([row], "Reset defaults", "Reset {} to its defaults?"):
            self.remember_change()
            self.filter_controller.reset_filter(self.item_id, self.chain[row]["id"])
            self.reload_chain(row)

    def update_meter(self):
        item = self.manager.store.items.get(self.item_id)
        if item is None:
            self.close()
            return

        if item["filters"] is not self.chain:
            self.chain = item["filters"]
            self.fill(max(self.filter_list.currentRow(), 0))
        self.show_current_values()
        has_active_filters = self.manager.store.has_active_filters(self.item_id)
        self.toggle_all_button.setText("Turn all off" if has_active_filters else "Turn all on")
        self.toggle_all_button.setEnabled(bool(self.chain))
        self.meter_label.setText("Filtered level" if has_active_filters else "Unfiltered level")
        target = self.manager.meter_target(self.item_id)
        self.meter.set_target(target)
        self.spectrum.set_target(target)

    def show_current_values(self):
        for number_field, slider, scale, control in self.control_fields.values():
            value = self.chain[self.filter_list.currentRow()]["values"].get(control.name, control.default)
            if number_field.value() == round(value * scale, number_field.decimals()):
                continue
            with QSignalBlocker(number_field), QSignalBlocker(slider):
                number_field.setValue(value * scale)
                slider.setValue(round((value - control.minimum) / (control.maximum - control.minimum) * STEPS))
        self.update_values_field()

    def show_failure(self, item_id, message):
        if item_id == self.item_id:
            self.update_meter()
            QMessageBox.warning(self, "Filters", message)

    def closeEvent(self, event):
        if FiltersWindow.current is not self:
            super().closeEvent(event)
            return

        self.manager.changed.disconnect(self.update_meter)
        self.filter_controller.failed.disconnect(self.show_failure)
        self.filter_controller.values_changed.disconnect(self.show_current_values)
        self.meter.set_target(None)
        self.spectrum.set_target(None)
        super().closeEvent(event)
        FiltersWindow.current = None
        QTimer.singleShot(0, lambda: self.deleteLater())