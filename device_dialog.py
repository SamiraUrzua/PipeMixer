from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QLineEdit, QListWidget, QListWidgetItem, QTabWidget, QVBoxLayout, QWidget

from store import MAXIMUM_NAME_LENGTH


class DeviceDialog(QDialog):
    def __init__(self, pipewire_manager, section, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add source" if section == "sources" else "Add output")
        self.pipewire_manager = pipewire_manager
        self.name_edit = None
        layout = QVBoxLayout(self)

        self.device_list = QListWidget()
        for node_id, port_name, properties in pipewire_manager.available_nodes(section):
            list_item = QListWidgetItem(pipewire_manager.node_label(properties, port_name))
            list_item.setData(Qt.ItemDataRole.UserRole, (node_id, port_name))
            self.device_list.addItem(list_item)
        self.device_list.setMinimumWidth(
            self.device_list.sizeHintForColumn(0)
            + self.device_list.verticalScrollBar().sizeHint().width()
            + 2 * self.device_list.frameWidth()
            + 24
        )
        self.device_list.itemDoubleClicked.connect(self.accept)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.device_list.itemSelectionChanged.connect(self.update_ok_button)

        if section == "outputs":
            virtual_mic_page = QWidget()
            virtual_mic_layout = QVBoxLayout(virtual_mic_page)
            virtual_mic_layout.addWidget(QLabel("Mic name"))
            self.name_edit = QLineEdit("PipeMixer Mic")
            self.name_edit.setMaxLength(MAXIMUM_NAME_LENGTH)
            self.name_edit.selectAll()
            self.name_edit.textChanged.connect(self.update_ok_button)
            virtual_mic_layout.addWidget(self.name_edit)
            virtual_mic_layout.addStretch()

            self.tabs = QTabWidget()
            self.tabs.addTab(virtual_mic_page, "Virtual mic")
            self.tabs.addTab(self.device_list, "Hardware")
            self.tabs.currentChanged.connect(self.update_ok_button)
            layout.addWidget(self.tabs)
            self.name_edit.setFocus()
        else:
            layout.addWidget(self.device_list if self.device_list.count() else QLabel("Nothing new to add"))

        layout.addWidget(buttons)
        self.update_ok_button()
        self.adjustSize()

    def update_ok_button(self):
        self.ok_button.setEnabled(bool(self.virtual_mic_name() or self.selected_device()))

    def virtual_mic_name(self):
        if self.name_edit is not None and self.tabs.currentIndex() == 0:
            return self.name_edit.text().strip()
        return None

    def selected_device(self):
        selected_items = self.device_list.selectedItems()
        if self.virtual_mic_name() is not None or not selected_items:
            return None

        node_id, port_name = selected_items[0].data(Qt.ItemDataRole.UserRole)
        return (node_id, port_name) if node_id in self.pipewire_manager.nodes else None