from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QStackedWidget, QVBoxLayout, QWidget


class DeviceDialog(QDialog):
    def __init__(self, pipewire_manager, media_classes, parent=None, title="Add source", offers_virtual_mic=False):
        super().__init__(parent)
        self.setObjectName("outputDialog" if offers_virtual_mic else "inputDialog")
        self.setWindowTitle(title)
        self.pipewire_manager = pipewire_manager
        self.name_edit = None

        layout = QVBoxLayout(self)
        self.pages = QStackedWidget()

        if offers_virtual_mic:
            tab_row = QHBoxLayout()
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
            layout.addLayout(tab_row)

            virtual_mic_page = QWidget()
            virtual_mic_layout = QVBoxLayout(virtual_mic_page)
            virtual_mic_layout.addWidget(QLabel("Mic name"))
            self.name_edit = QLineEdit("PipeMixer Mic")
            self.name_edit.setObjectName("virtualMicName")
            self.name_edit.selectAll()
            virtual_mic_layout.addWidget(self.name_edit)
            virtual_mic_layout.addStretch()
            self.pages.addWidget(virtual_mic_page)

        self.device_list = QListWidget()
        self.device_list.setObjectName("hardwareList" if offers_virtual_mic else "sourceList")
        for node_id, port_name, properties in pipewire_manager.available_nodes(media_classes):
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
        self.pages.addWidget(
            self.device_list if self.device_list.count() or offers_virtual_mic else QLabel("Nothing new to add")
        )
        layout.addWidget(self.pages)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)

        if self.name_edit is not None:
            self.name_edit.textChanged.connect(self.update_ok_button)
        self.device_list.itemSelectionChanged.connect(self.update_ok_button)
        self.pages.currentChanged.connect(self.update_ok_button)
        self.update_ok_button()
        self.adjustSize()

    def update_ok_button(self):
        virtual_mic_name = self.virtual_mic_name()
        self.ok_button.setEnabled(
            bool(self.device_list.selectedItems()) if virtual_mic_name is None else bool(virtual_mic_name)
        )

    def virtual_mic_name(self):
        if self.name_edit is not None and self.pages.currentIndex() == 0:
            return self.name_edit.text().strip()
        return None

    def selected_node_id(self):
        if self.virtual_mic_name() is not None:
            return None

        for list_item in self.device_list.selectedItems():
            node_id, _ = list_item.data(Qt.ItemDataRole.UserRole)
            if node_id in self.pipewire_manager.nodes:
                return node_id
        return None

    def selected_port_name(self):
        for list_item in self.device_list.selectedItems():
            return list_item.data(Qt.ItemDataRole.UserRole)[1]
        return None