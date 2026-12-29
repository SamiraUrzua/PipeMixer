import re
from pathlib import Path

from PySide6.QtCore import QRegularExpression, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QSyntaxHighlighter, QTextCharFormat, QTextCursor, QTextFormat
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QPlainTextEdit, QPushButton, QTextEdit, QVBoxLayout, QWidget)

import filters
from script_engine import DEFAULT_DEVICES
from script_lines import (FIELDS, INDENT, KEYWORDS, LINE_KINDS, RESERVED_NAMES, code_from_words, indent_lines,
                          is_definition, quote, read_definitions, read_line, rename_variable, split_indentation,
                          words_from_code)
from theme import theme

SAVE_DELAY_MILLISECONDS = 500
DEFINITION_BOX_PADDING = 40
LINE_DIALOG_FIELD_WIDTH = 400
TAB_WIDTH_CHARACTERS = 4
DEFAULT_FONT_SIZE = 13
MINIMUM_FONT_SIZE = 8
MAXIMUM_FONT_SIZE = 32
WHEEL_STEP = 120
SOUND_FILE_FILTER = "Sounds (*.wav *.flac *.ogg *.oga *.opus *.mp3 *.aiff *.aif);;All files (*)"
BLOCK_KINDS = ("function", "if", "for", "while")
COLOR_RULES = (
    (rf"\b(?:{'|'.join(sorted(KEYWORDS))})\b", "syntax_block"),
    (r"\b(?:input|hotkey|wait|print|pressed|released)\b", "syntax_action"),
    (r"(?<=\w[.:])[A-Za-z_]\w*", "syntax_action"),
    (r"^\s*[A-Z][a-z]+(?: on| off)?\b", "syntax_action"),
    (r"(?<== )(?:settings|volume)\b", "syntax_action"),
    (r"\b(?:\d+(?:\.\d+)?|true|false|nil)\b", "syntax_number"),
    (r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'", "syntax_string"),
)


def input_choices(manager, kind, source_id=None):
    """The (text, id, filter type) options of an input."""
    items = manager.store.items
    if kind == "sound":
        return [(Path(sound_path).stem, sound_id, "") for sound_id, sound_path in manager.store.data["sounds"].items()]
    if kind == "device":
        return [(label, device_id, "") for device_id, (label, _) in DEFAULT_DEVICES.items()] + [
            (item["display_name"], item_id, "") for item_id, item in items.items()
        ]
    if source_id in DEFAULT_DEVICES:
        source_id = manager.default_item_id(source_id.removeprefix("default_"))
    return [
        (filters.filter_title(entry), entry["id"], entry["type"])
        for entry in items.get(source_id, {}).get("filters", [])
    ]


def chosen_index(choices, chosen_id, filter_type):
    """A filter that is not chosen yet falls back to the first one of its type, like when the script runs."""
    choice_ids = [choice_id for _, choice_id, _ in choices]
    filter_types = [choice_type for _, _, choice_type in choices]
    if chosen_id in choice_ids:
        return choice_ids.index(chosen_id)
    return filter_types.index(filter_type) if filter_type and filter_type in filter_types else -1


def choose_sound(parent):
    return QFileDialog.getOpenFileName(parent, "Choose a sound", str(Path.home()), SOUND_FILE_FILTER)[0]


class LineDialog(QDialog):
    def __init__(self, manager, definitions, parent):
        super().__init__(parent)
        self.manager = manager
        self.definitions = definitions
        self.fields = {}
        self.fields_widget = None
        self.setWindowTitle("Add line")

        self.kind_box, self.mode_box = QComboBox(), QComboBox()
        self.kind_box.setMinimumWidth(LINE_DIALOG_FIELD_WIDTH)
        for kind, (label, _) in LINE_KINDS.items():
            self.kind_box.addItem(label, kind)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.dialog_layout = QVBoxLayout(self)
        self.dialog_layout.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)
        for widget in (self.kind_box, self.mode_box, self.buttons):
            self.dialog_layout.addWidget(widget)
        self.kind_box.currentIndexChanged.connect(self.fill_modes)
        self.mode_box.currentIndexChanged.connect(self.show_fields)
        self.fill_modes()

    def variant(self):
        return LINE_KINDS[self.kind_box.currentData()][1][self.mode_box.currentData()]

    def fill_modes(self):
        with QSignalBlocker(self.mode_box):
            self.mode_box.clear()
            for mode, variant in LINE_KINDS[self.kind_box.currentData()][1].items():
                self.mode_box.addItem(variant.label, mode)
        self.mode_box.setVisible(self.mode_box.count() > 1)
        self.show_fields()

    def show_fields(self):
        if self.fields_widget is not None:
            self.fields_widget.hide()
            self.fields_widget.deleteLater()
        self.fields = {}
        self.fields_widget = QWidget()
        form = QFormLayout(self.fields_widget)
        form.setContentsMargins(0, 0, 0, 0)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        placeholders = self.variant().placeholders
        for placeholder, field in FIELDS.items():
            if field.label and placeholder in placeholders:
                field_box = self.fields[placeholder] = QComboBox()
                field_box.setEditable(field.is_editable)
                field_box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
                field_box.currentTextChanged.connect(self.refresh_fields)
                form.addRow(field.label, field_box)
        if self.kind_box.currentData() == "define_sound":
            sound_button = QPushButton("Choose file\u2026")
            sound_button.setAutoDefault(False)
            sound_button.clicked.connect(self.add_sound)
            form.addRow("", sound_button)
        self.refresh_fields()
        self.dialog_layout.insertWidget(2, self.fields_widget)
        self.fields_widget.show()

    def refresh_fields(self):
        for placeholder, field_box in self.fields.items():
            options = self.options(placeholder)
            if options != [field_box.itemText(index) for index in range(field_box.count())]:
                with QSignalBlocker(field_box):
                    field_box.clear()
                    field_box.addItems(options)

        values = self.values()
        is_ready = all(re.fullmatch(FIELDS[placeholder].pattern, text) for placeholder, text in values.items())
        if "chosen_id" in self.fields:
            is_ready = is_ready and bool(self.choice()[1])
        name = values.get("new_variable")
        if name is not None:
            definition = self.definitions.get(name)
            is_ready = is_ready and name not in RESERVED_NAMES and (
                definition is None or ("chosen_id" not in self.fields and definition.kind in ("settings", "number"))
            )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(is_ready)

    def options(self, placeholder):
        if placeholder == "chosen_id":
            return [text for text, _, _ in self.choices()]
        if placeholder == "new_variable":
            return [self.suggested_name()]

        field = FIELDS[placeholder]
        options = [field.default] if field.default else []
        if placeholder in ("control", "setting_value"):
            definition = self.definitions.get(self.fields["filter"].currentText())
            filter_type = definition.filter_type if definition else None
            controls = filters.filter_definition(filter_type)[1]
            if placeholder == "control":
                return [control.label for control in controls]
            if controls:
                control = controls[self.fields["control"].currentIndex()]
                scale, decimals = filters.display_format(filter_type, control)
                numbers = (control.default, control.minimum, control.maximum)
                options = [f"{number * scale:.{decimals}f}" for number in numbers]
        return options + self.names_of(field.name_kinds)

    def names_of(self, kinds):
        names = []
        for name, definition in self.definitions.items():
            kind = definition.kind
            if kind == "device":
                if definition.chosen_id in DEFAULT_DEVICES:
                    kind = DEFAULT_DEVICES[definition.chosen_id][1]
                elif definition.chosen_id in self.manager.store.items:
                    kind = self.manager.store.device_kind(definition.chosen_id)
            if kind in kinds or (kind == "device" and {"app", "microphone", "output"} & set(kinds)):
                names.append(name)
        return names

    def choices(self):
        source = self.definitions.get(self.fields["source"].currentText()) if "source" in self.fields else None
        return input_choices(self.manager, self.mode_box.currentData(), source.chosen_id if source else None)

    def add_sound(self):
        sound_path = choose_sound(self)
        if sound_path:
            sound_id = self.manager.store.add_sound(sound_path)
            self.refresh_fields()
            self.fields["chosen_id"].setCurrentIndex(chosen_index(self.choices(), sound_id, ""))

    def choice(self):
        choice_row = self.fields["chosen_id"].currentIndex()
        return self.choices()[choice_row] if choice_row >= 0 else ("", "", "")

    def suggested_name(self):
        if "chosen_id" not in self.fields:
            source = self.fields.get("filter") or self.fields.get("device")
            return f"saved_{source.currentText()}" if source else "number"

        text, _, filter_type = self.choice()
        if filter_type:
            text = re.sub(r"\s*\([^()]*\)$", "", text).partition(":")[0]
        base_name = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
        if base_name[:1].isdigit() or base_name in RESERVED_NAMES:
            base_name = f"{self.mode_box.currentData()}_{base_name}"
        name, number = base_name, 2
        while name in self.definitions:
            name = f"{base_name}_{number}"
            number += 1
        return name

    def values(self):
        values = {placeholder: field_box.currentText().strip() for placeholder, field_box in self.fields.items()}
        if "control" in values:
            values["control"] = quote(values["control"])
        if "chosen_id" in values:
            _, chosen_id, filter_type = self.choice()
            values.update(chosen_id=quote(chosen_id), filter_type=quote(filter_type))
        return values

    def code_line(self):
        return self.variant().template.format(**self.values())


class ScriptHighlighter(QSyntaxHighlighter):
    def __init__(self, document):
        super().__init__(document)
        self.rules = [(QRegularExpression(pattern), color_name) for pattern, color_name in COLOR_RULES]
        self.names = []
        self.hidden_format = QTextCharFormat()
        self.hidden_format.setForeground(QColor(Qt.GlobalColor.transparent))
        self.hidden_format.setProperty(QTextFormat.Property.FontPixelSize, 1)
        self.code_part = QRegularExpression(r"^(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|(?!--).)*")

    def set_names(self, names):
        if names != self.names:
            self.names = names
            self.rehighlight()

    def highlightBlock(self, text):
        rules = list(self.rules)
        if self.names:
            rules.insert(0, (QRegularExpression(rf"\b(?:{'|'.join(self.names)})\b"), "syntax_name"))
        for expression, color_name in rules:
            color = theme.color(color_name)
            matches = expression.globalMatch(text)
            while matches.hasNext():
                match = matches.next()
                self.setFormat(match.capturedStart(), match.capturedLength(), color)
        comment_start = self.code_part.match(text).capturedLength()
        self.setFormat(comment_start, len(text) - comment_start, theme.color("syntax_comment"))
        if is_definition(read_line(text)):
            hidden_start = text.index("=") + 1
            self.setFormat(hidden_start, len(text) - hidden_start, self.hidden_format)


class DefinitionBox(QComboBox):
    def wheelEvent(self, event):
        event.ignore()


class ScriptEditor(QPlainTextEdit):
    """In simple mode the text is in plain words, and it is turned back into code line by line."""

    def __init__(self, manager, save_script):
        super().__init__()
        self.setObjectName("codeEditor")
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setAcceptDrops(False)
        self.manager = manager
        self.save_script = save_script
        self.script = None
        self.is_simple = manager.store.data["simple_scripts"]
        self.is_undoing = False
        self.current_row = 0
        self.error_line = None
        self.row_names = []
        self.shown_definitions = []
        self.definition_boxes = {}
        self.highlighter = ScriptHighlighter(self.document())
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(SAVE_DELAY_MILLISECONDS)
        self.save_timer.timeout.connect(self.save)
        self.textChanged.connect(self.save_timer.start)
        self.textChanged.connect(self.update_definition_boxes)
        self.cursorPositionChanged.connect(self.follow_cursor)
        self.updateRequest.connect(self.place_definition_boxes)
        manager.changed.connect(self.refresh_choices)
        theme.changed.connect(self.refresh_colors)
        self.wheel_distance = 0
        self.set_font_size(DEFAULT_FONT_SIZE)

    def showEvent(self, event):
        super().showEvent(event)
        self.update_definition_boxes()

    def refresh_choices(self):
        if self.isVisible():
            self.update_definition_boxes()

    def refresh_colors(self):
        self.highlighter.rehighlight()
        self.show_error(self.error_line)

    def set_font_size(self, font_size):
        self.font_size = min(max(font_size, MINIMUM_FONT_SIZE), MAXIMUM_FONT_SIZE)
        self.setStyleSheet(
            f"#codeEditor {{ font-size: {self.font_size}px; }}"
            f"#codeEditor QComboBox {{ font-size: {self.font_size - 1}px; }}"
        )
        self.ensurePolished()
        self.setTabStopDistance(TAB_WIDTH_CHARACTERS * self.fontMetrics().horizontalAdvance(" "))
        self.shown_definitions = None
        self.update_definition_boxes()

    def wheelEvent(self, event):
        if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            super().wheelEvent(event)
            return
        self.wheel_distance += event.angleDelta().y()
        steps = int(self.wheel_distance / WHEEL_STEP)
        if steps:
            self.wheel_distance -= steps * WHEEL_STEP
            self.set_font_size(self.font_size + steps)
        event.accept()

    def code_lines(self):
        lines = self.toPlainText().split("\n")
        return [code_from_words(line) for line in lines] if self.is_simple else lines

    def show_code_lines(self, code_lines):
        self.shown_definitions = None
        self.setPlainText("\n".join(map(words_from_code, code_lines) if self.is_simple else code_lines))
        self.remember_names(code_lines)

    def load(self, script):
        self.script = script
        self.show_code_lines(script["code"].split("\n") if script else [""])

    def set_simple(self, is_simple):
        row = self.textCursor().blockNumber()
        code_lines = self.code_lines()
        self.is_simple = is_simple
        self.manager.store.set_setting("simple_scripts", is_simple)
        self.show_code_lines(code_lines)
        self.move_to_row(row)

    def save(self):
        self.save_timer.stop()
        code_lines = self.code_lines()
        self.highlighter.set_names(list(read_definitions(code_lines)))
        code = "\n".join(code_lines)
        if self.script is not None and code != self.script["code"]:
            self.save_script(self.script["id"], code)

    def remember_names(self, code_lines):
        lines = map(read_line, code_lines)
        self.row_names = [line.values.get("new_variable") if line else None for line in lines]
        self.highlighter.set_names(list(read_definitions(code_lines)))

    def move_to_row(self, row):
        cursor = QTextCursor(self.document().findBlockByNumber(min(row, self.blockCount() - 1)))
        cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
        self.setTextCursor(cursor)

    def follow_cursor(self):
        row = self.textCursor().blockNumber()
        if row != self.current_row:
            self.current_row = row
            if self.is_simple and not self.is_undoing:
                QTimer.singleShot(0, self.tidy_other_lines)

    def tidy_other_lines(self):
        """Renames a variable everywhere after its name changed, indents, and puts finished lines in plain words."""
        code_lines = self.code_lines()
        previous_names = self.row_names
        self.remember_names(code_lines)
        was_renamed = False
        if len(previous_names) == len(self.row_names):
            for old_name, new_name in zip(previous_names, self.row_names):
                is_rename = old_name and new_name and old_name not in self.row_names
                if is_rename and self.row_names.count(new_name) == 1:
                    code_lines = rename_variable(code_lines, old_name, new_name)
                    was_renamed = True

        cursor = QTextCursor(self.document())
        cursor.beginEditBlock()
        for row, code_line in enumerate(indent_lines(code_lines)):
            block = self.document().findBlockByNumber(row)
            words_line = words_from_code(code_line)
            if block.text() != words_line and (row != self.current_row or was_renamed):
                cursor.setPosition(block.position())
                cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
                cursor.insertText(words_line)
        cursor.endEditBlock()

    def replace_lines(self, first_row, end_row, new_lines):
        code_lines = self.code_lines()
        code_lines[first_row:end_row] = new_lines
        code_lines = indent_lines(code_lines)
        self.shown_definitions = None
        cursor = QTextCursor(self.document())
        cursor.select(QTextCursor.SelectionType.Document)
        cursor.insertText("\n".join(map(words_from_code, code_lines) if self.is_simple else code_lines))
        self.remember_names(code_lines)
        self.save_timer.stop()
        self.save_script(self.script["id"], "\n".join(code_lines))
        self.move_to_row(first_row)

    def add_line(self):
        if self.script is None:
            return
        code_lines = self.code_lines()
        dialog = LineDialog(self.manager, read_definitions(code_lines), self.window())
        if not dialog.exec():
            return

        kind = dialog.kind_box.currentData()
        new_lines = [dialog.code_line(), "end"] if kind in BLOCK_KINDS else [dialog.code_line()]
        row = self.textCursor().blockNumber()
        end_row = row + 1
        if kind == "function":
            row = end_row = len(code_lines)
        elif kind.startswith("define_"):
            definition_rows = [index for index, line in enumerate(code_lines) if is_definition(read_line(line))]
            row = end_row = definition_rows[-1] + 1 if definition_rows else 0
        elif code_lines[row].strip():
            row = end_row
        self.replace_lines(row, end_row, new_lines)

    def definition_choices(self, line, code_lines):
        source = read_definitions(code_lines).get(line.values.get("source"))
        return input_choices(self.manager, line.mode, source.chosen_id if source else None)

    def update_definition_boxes(self):
        definitions = []
        if self.script is not None:
            code_lines = self.code_lines()
            definitions = [
                (row, line, self.definition_choices(line, code_lines))
                for row, line in enumerate(map(read_line, code_lines))
                if is_definition(line)
            ]
        if definitions == self.shown_definitions:
            return

        self.shown_definitions = definitions
        for definition_box in self.definition_boxes.values():
            definition_box.hide()
            definition_box.deleteLater()
        self.definition_boxes = {}
        for row, line, choices in definitions:
            definition_box = self.definition_boxes[row] = DefinitionBox(self.viewport())
            definition_box.setPlaceholderText("Choose\u2026")
            suffix = f" of {line.values['source']}" if line.mode == "filter" else ""
            definition_box.addItems([f"{text}{suffix}" for text, _, _ in choices])
            if line.mode == "sound":
                definition_box.addItem("Choose file\u2026")
            chosen_id = line.values["chosen_id"].strip('"')
            filter_type = line.values.get("filter_type", "").strip('"')
            definition_box.setCurrentIndex(chosen_index(choices, chosen_id, filter_type))
            list_view = definition_box.view()
            list_view.setMinimumWidth(list_view.sizeHintForColumn(0) + DEFINITION_BOX_PADDING)
            definition_box.activated.connect(
                lambda choice_row, row=row: QTimer.singleShot(0, lambda: self.change_definition(row, choice_row))
            )
            definition_box.show()
        self.place_definition_boxes()

    def place_definition_boxes(self):
        """Each box covers the code after the equals sign of its line."""
        for row, definition_box in self.definition_boxes.items():
            block = self.document().findBlockByNumber(row)
            area = self.blockBoundingGeometry(block).translated(self.contentOffset())
            name = block.text().partition("=")[0]
            left = area.left() + self.document().documentMargin() + self.fontMetrics().horizontalAdvance(f"{name}= ")
            shown_text = definition_box.currentText() or definition_box.placeholderText()
            width = definition_box.fontMetrics().horizontalAdvance(shown_text) + DEFINITION_BOX_PADDING
            definition_box.setGeometry(round(left), round(area.top()), width, round(area.height()))

    def change_definition(self, row, choice_row):
        code_lines = self.code_lines()
        line = read_line(code_lines[row]) if row < len(code_lines) else None
        if not is_definition(line):
            return
        choices = self.definition_choices(line, code_lines)
        if choice_row < len(choices):
            choice = choices[choice_row]
        else:
            sound_path = choose_sound(self.window())
            if not sound_path:
                self.shown_definitions = None
                self.update_definition_boxes()
                return
            choice = ("", self.manager.store.add_sound(sound_path), "")

        values = {**line.values, "chosen_id": quote(choice[1]), "filter_type": quote(choice[2])}
        code_line = LINE_KINDS[line.kind][1][line.mode].template.format(**values)
        self.replace_lines(row, row + 1, [code_line])

    def show_error(self, error_line):
        self.error_line = error_line
        selections = []
        if error_line is not None:
            selection = QTextEdit.ExtraSelection()
            selection.format.setBackground(theme.color("error_line"))
            selection.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
            selection.cursor = QTextCursor(self.document().findBlockByNumber(error_line - 1))
            selections.append(selection)
        self.setExtraSelections(selections)

    def indent_row(self, row):
        """Moves a line to where its block puts it, and tells whether it had to move."""
        code_lines = self.code_lines()
        code_lines[row] = code_lines[row].strip() or "_"
        indentation, _ = split_indentation(indent_lines(code_lines)[row])
        block = self.document().findBlockByNumber(row)
        current_indentation, _ = split_indentation(block.text())
        if current_indentation == indentation:
            return False
        cursor = QTextCursor(block)
        cursor.setPosition(block.position() + len(current_indentation), QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(indentation)
        return True

    def keyPressEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            zoomed_sizes = {
                Qt.Key.Key_Plus: self.font_size + 1,
                Qt.Key.Key_Equal: self.font_size + 1,
                Qt.Key.Key_Minus: self.font_size - 1,
                Qt.Key.Key_0: DEFAULT_FONT_SIZE,
            }
            if event.key() in zoomed_sizes:
                self.set_font_size(zoomed_sizes[event.key()])
                return

        keys = QKeySequence.StandardKey
        cursor = self.textCursor()
        clipboard = QApplication.clipboard()
        first_row = self.document().findBlock(cursor.selectionStart()).blockNumber()
        last_row = self.document().findBlock(cursor.selectionEnd()).blockNumber()
        if self.is_simple and (event.matches(keys.Copy) or event.matches(keys.Cut)):
            clipboard.setText("\n".join(self.code_lines()[first_row:last_row + 1]) + "\n")
            if event.matches(keys.Cut):
                self.replace_lines(first_row, last_row + 1, [])
        elif self.is_simple and event.matches(keys.Paste) and clipboard.text().endswith("\n"):
            pasted_lines = clipboard.text().splitlines()
            self.replace_lines(first_row, first_row, pasted_lines)
            self.move_to_row(first_row + len(pasted_lines))
        elif event.key() == Qt.Key.Key_Tab:
            was_indented = any([self.indent_row(row) for row in range(first_row, last_row + 1)])
            if not was_indented and not self.is_simple and not cursor.hasSelection():
                cursor.insertText(INDENT)
        else:
            self.is_undoing = event.matches(keys.Undo) or event.matches(keys.Redo)
            super().keyPressEvent(event)
            self.is_undoing = False
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.indent_row(self.textCursor().blockNumber())