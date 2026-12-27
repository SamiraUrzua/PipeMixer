from fnmatch import fnmatchcase

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialogButtonBox, QGroupBox, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout,
                               QWidget)

import filters
from filter_tables import ADVANCED_FILTERS

FILTER_SOURCES = ("PipeWire", "RNNoise", "DeepFilterNet", "LSP", "SWH")


class FiltersManagerWindow(QWidget):
    def __init__(self, manager):
        super().__init__()
        self.setObjectName("secondaryWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self).activated.connect(self.close)
        self.manager = manager
        self.busy = False
        self.setWindowTitle("Manage filters")
        self.resize(560, 690)

        packages_box = QGroupBox("Packages")
        packages_layout = QVBoxLayout(packages_box)
        self.package_widgets = {}
        for package_kind, (package_name, description, _) in filters.PACKAGES.items():
            description_label = QLabel(f"<b>{package_name}</b><br>{description}")
            description_label.setWordWrap(True)
            status_label = QLabel()
            action_button = QPushButton()
            action_button.clicked.connect(lambda _, package_kind=package_kind: self.change_package(package_kind))
            package_row = QHBoxLayout()
            package_row.addWidget(description_label, 1)
            package_row.addWidget(status_label)
            package_row.addWidget(action_button)
            packages_layout.addLayout(package_row)
            self.package_widgets[package_kind] = (status_label, action_button)

        filters_box = QGroupBox("Filters shown in + Add")
        filters_layout = QVBoxLayout(filters_box)
        self.search_field = QLineEdit()
        self.search_field.setPlaceholderText("Search filters")
        self.search_field.setClearButtonEnabled(True)
        self.search_field.textChanged.connect(self.show_matches)
        self.source_box = QComboBox()
        self.source_box.addItem("All sources")
        self.source_box.addItems(FILTER_SOURCES)
        self.source_box.currentIndexChanged.connect(self.show_matches)
        search_row = QHBoxLayout()
        search_row.addWidget(self.search_field, 1)
        search_row.addWidget(self.source_box)
        self.advanced_checkbox = QCheckBox()
        self.advanced_checkbox.setChecked(self.manager.store.data.get("show_advanced_filters", False))
        self.advanced_checkbox.toggled.connect(self.toggle_advanced)
        self.filter_list = QListWidget()
        self.filter_list.itemChanged.connect(self.save_choice)
        filters_layout.addLayout(search_row)
        filters_layout.addWidget(self.advanced_checkbox)
        filters_layout.addWidget(self.filter_list)

        close_buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_buttons.rejected.connect(self.close)

        layout = QVBoxLayout(self)
        layout.addWidget(packages_box)
        layout.addWidget(filters_box, 1)
        layout.addWidget(close_buttons)

    def showEvent(self, event):
        super().showEvent(event)
        if not event.spontaneous():
            self.search_field.clear()
            self.source_box.setCurrentIndex(0)
            self.refresh()

    def refresh(self):
        for package_kind, (status_label, action_button) in self.package_widgets.items():
            installed_path = filters.plugin_path(package_kind)
            installed_by_system = (package_kind not in filters.SYSTEM_PACKAGES and installed_path is not None
                                   and installed_path.parent != filters.LOCAL)
            status_label.setText("Not installed" if installed_path is None else
                                 "Installed by system" if installed_by_system else "Installed")
            action_button.setText("Install" if installed_path is None else "Uninstall")
            action_button.setVisible(not installed_by_system)

        enabled_kinds = self.manager.store.data["enabled_filters"]
        self.filter_list.blockSignals(True)
        self.filter_list.clear()
        for kind, (title, _) in sorted(filters.FILTERS.items(), key=lambda item: item[0] not in enabled_kinds):
            missing_plugin = kind in filters.PLUGINS and filters.plugin_path(kind) is None
            missing_builtin = not filters.builtin_available(kind)
            if missing_plugin or missing_builtin:
                continue
            list_item = QListWidgetItem(title)
            list_item.setData(Qt.ItemDataRole.UserRole, kind)
            list_item.setFlags(list_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            list_item.setCheckState(Qt.CheckState.Checked if kind in enabled_kinds else Qt.CheckState.Unchecked)
            self.filter_list.addItem(list_item)
        self.filter_list.blockSignals(False)
        self.show_matches()

    def show_matches(self):
        search_text = self.search_field.text().casefold()
        source_suffix = f"({self.source_box.currentText()})" if self.source_box.currentIndex() > 0 else ""
        show_advanced = self.advanced_checkbox.isChecked()
        hidden_advanced_count = 0
        for row in range(self.filter_list.count()):
            list_item = self.filter_list.item(row)
            title = list_item.text()
            kind = list_item.data(Qt.ItemDataRole.UserRole)
            plugin = filters.PLUGINS.get(kind, {})
            searchable_names = f"{title}\n{plugin.get('original_name', '')}".casefold()
            matches = search_text in searchable_names and title.endswith(source_suffix)
            is_advanced = any(fnmatchcase(kind, pattern) for pattern in ADVANCED_FILTERS)
            hidden_as_advanced = (matches and is_advanced and not show_advanced
                                  and list_item.checkState() != Qt.CheckState.Checked)
            hidden_advanced_count += hidden_as_advanced
            list_item.setHidden(not matches or hidden_as_advanced)
        hidden_note = f" ({hidden_advanced_count} hidden)" if hidden_advanced_count else ""
        self.advanced_checkbox.setText(f"Show advanced filters{hidden_note}")

    def toggle_advanced(self, show_advanced):
        self.manager.store.set_setting("show_advanced_filters", show_advanced)
        self.show_matches()

    def save_choice(self, list_item):
        enabled_kinds = set(self.manager.store.data["enabled_filters"])
        kind = list_item.data(Qt.ItemDataRole.UserRole)
        if list_item.checkState() == Qt.CheckState.Checked:
            enabled_kinds.add(kind)
        else:
            enabled_kinds.discard(kind)
        self.manager.store.set_setting("enabled_filters", sorted(enabled_kinds))

    def change_package(self, package_kind):
        package_name, _, familiar_kinds = filters.PACKAGES[package_kind]
        installing = filters.plugin_path(package_kind) is None
        previous_chains = {}
        if not installing:
            uses_system_package = package_kind in filters.SYSTEM_PACKAGES
            removed_kinds = {kind for kind in filters.PLUGINS
                             if kind == package_kind or kind.startswith(f"{package_kind}_")}
            affected_names = []
            for item_id, item in self.manager.store.items.items():
                if any(entry["type"] in removed_kinds for entry in item.get("filters", [])):
                    previous_chains[item_id] = item["filters"]
                    affected_names.append(item["display_name"])
            message = f"Uninstall {package_name}?"
            if uses_system_package:
                message += ("\n\nThis affects all users and may break or remove other apps "
                            "that depend on these plugins.")
            if affected_names:
                message += f"\n\nIts filters will be removed from: {', '.join(affected_names)}."
            if QMessageBox.question(self, "Uninstall", message) != QMessageBox.StandardButton.Yes:
                return

        self.busy = True
        for _, action_button in self.package_widgets.values():
            action_button.setEnabled(False)
        self.package_widgets[package_kind][1].setText("Installing\u2026" if installing else "Uninstalling\u2026")

        def finish(error):
            self.busy = False
            for _, action_button in self.package_widgets.values():
                action_button.setEnabled(True)
            if error is not None:
                for item_id, chain in previous_chains.items():
                    if item_id in self.manager.store.items:
                        self.manager.set_filters(item_id, chain)
            elif installing:
                enabled_kinds = set(self.manager.store.data["enabled_filters"]) | set(familiar_kinds)
                self.manager.store.set_setting("enabled_filters", sorted(enabled_kinds))
                for item_id, item in self.manager.store.sources.items():
                    if any(entry["type"] == package_kind or entry["type"].startswith(f"{package_kind}_")
                           for entry in item.get("filters", [])):
                        self.manager.update_filter_service(item_id, item["display_name"], item["filters"])
            self.refresh()
            if error is not None:
                details = str(getattr(error, "stderr", None) or error)
                QMessageBox.warning(self, "Install failed" if installing else "Uninstall failed", details)

        for item_id, chain in previous_chains.items():
            remaining_chain = [entry for entry in chain if entry["type"] not in removed_kinds]
            self.manager.set_filters(item_id, remaining_chain)
        change_plugin = filters.download_plugin if installing else filters.uninstall_plugin
        self.manager.run_in_background(lambda: change_plugin(package_kind), finish)

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
            return
        super().closeEvent(event)