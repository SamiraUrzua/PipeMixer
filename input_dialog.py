from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QListWidget, QListWidgetItem, QVBoxLayout


class InputDialog(QDialog):
    def __init__(
        self,
        pipewire_manager,
        parent=None,
        title="Add source",
        groups=(
            ("Microphones", ("Audio/Source", "Audio/Source/Virtual")),
            ("Apps", ("Stream/Output/Audio",)),
        ),
    ):
        super().__init__(parent)
        self.setObjectName("inputDialog")
        self.setWindowTitle(title)
        self.pipewire_manager = pipewire_manager
        self.source_lists = []

        layout = QVBoxLayout(self)

        for group_label, media_classes in groups:
            available_nodes = pipewire_manager.available_nodes(media_classes)
            if not available_nodes:
                continue

            source_list = QListWidget()
            source_list.setObjectName("sourceList")

            label_key = "application.name" if media_classes[0].startswith("Stream/") else "node.description"
            for node_id, properties in available_nodes:
                list_item = QListWidgetItem(properties.get(label_key) or properties["node.name"])
                list_item.setData(Qt.ItemDataRole.UserRole, node_id)
                source_list.addItem(list_item)

            source_list.setMinimumWidth(
                source_list.sizeHintForColumn(0)
                + source_list.verticalScrollBar().sizeHint().width()
                + 2 * source_list.frameWidth()
                + 24
            )

            layout.addWidget(QLabel(group_label))
            layout.addWidget(source_list)
            self.source_lists.append(source_list)

        if not self.source_lists:
            layout.addWidget(QLabel("Nothing new to add"))

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.adjustSize()

        ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok_button.setEnabled(False)

        for source_list in self.source_lists:
            source_list.itemSelectionChanged.connect(
                lambda: ok_button.setEnabled(any(each_list.selectedItems() for each_list in self.source_lists))
            )
            source_list.itemSelectionChanged.connect(
                lambda changed_list=source_list: self.clear_other_lists(changed_list)
            )
            source_list.itemDoubleClicked.connect(self.accept)

    def clear_other_lists(self, changed_list):
        if changed_list.selectedItems():
            for source_list in self.source_lists:
                if source_list is not changed_list:
                    source_list.clearSelection()

    def selected_node_id(self):
        for source_list in self.source_lists:
            for list_item in source_list.selectedItems():
                node_id = list_item.data(Qt.ItemDataRole.UserRole)
                if node_id in self.pipewire_manager.nodes:
                    return node_id
        return None