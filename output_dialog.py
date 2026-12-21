from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QStackedWidget, QVBoxLayout, QWidget


class OutputDialog(QDialog):
    def __init__(self, pipewire_manager, parent=None):
        super().__init__(parent)
        self.setObjectName("outputDialog")
        self.setWindowTitle("Add output")
        self.pipewire_manager = pipewire_manager

        layout = QVBoxLayout(self)
        tab_row = QHBoxLayout()
        self.pages = QStackedWidget()

        for page_index, (tab_label, object_name) in enumerate(
            (("Virtual mic", "virtualMicTab"), ("Hardware", "hardwareTab"))
        ):
            tab_button = QPushButton(tab_label)
            tab_button.setObjectName(object_name)
            tab_button.setCheckable(True)
            tab_button.setAutoExclusive(True)
            tab_button.setAutoDefault(False)
            tab_button.setChecked(page_index == 0)
            tab_button.clicked.connect(lambda _, index=page_index: self.pages.setCurrentIndex(index))
            tab_row.addWidget(tab_button)

        virtual_mic_page = QWidget()
        virtual_mic_layout = QVBoxLayout(virtual_mic_page)
        virtual_mic_layout.addWidget(QLabel("Mic name"))
        self.name_edit = QLineEdit("PipeMixer Mic")
        self.name_edit.setObjectName("virtualMicName")
        self.name_edit.selectAll()
        virtual_mic_layout.addWidget(self.name_edit)
        virtual_mic_layout.addStretch()
        self.pages.addWidget(virtual_mic_page)

        self.hardware_list = QListWidget()
        self.hardware_list.setObjectName("hardwareList")
        for node_id, properties in pipewire_manager.available_nodes(("Audio/Sink",)):
            list_item = QListWidgetItem(properties.get("node.description") or properties["node.name"])
            list_item.setData(Qt.ItemDataRole.UserRole, node_id)
            self.hardware_list.addItem(list_item)
        self.hardware_list.setMinimumWidth(
            self.hardware_list.sizeHintForColumn(0)
            + self.hardware_list.verticalScrollBar().sizeHint().width()
            + 2 * self.hardware_list.frameWidth()
            + 24
        )
        self.hardware_list.itemDoubleClicked.connect(self.accept)
        self.pages.addWidget(self.hardware_list)

        layout.addLayout(tab_row)
        layout.addWidget(self.pages)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)

        self.name_edit.textChanged.connect(self.update_ok_button)
        self.hardware_list.itemSelectionChanged.connect(self.update_ok_button)
        self.pages.currentChanged.connect(self.update_ok_button)
        self.update_ok_button()
        self.adjustSize()

    def update_ok_button(self):
        if self.pages.currentIndex() == 0:
            self.ok_button.setEnabled(bool(self.name_edit.text().strip()))
        else:
            self.ok_button.setEnabled(bool(self.hardware_list.selectedItems()))

    def virtual_mic_name(self):
        if self.pages.currentIndex() == 0:
            return self.name_edit.text().strip()
        return None

    def selected_node_id(self):
        if self.pages.currentIndex() == 0:
            return None

        for list_item in self.hardware_list.selectedItems():
            node_id = list_item.data(Qt.ItemDataRole.UserRole)
            if node_id in self.pipewire_manager.nodes:
                return node_id
        return None