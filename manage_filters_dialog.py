import subprocess

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout)

import filters


class ManageFiltersDialog(QDialog):
    def __init__(self, manager, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.setWindowTitle("Manage filters")
        self.resize(560, 620)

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
        self.filter_list = QListWidget()
        self.filter_list.itemChanged.connect(self.save_choice)
        filters_layout.addWidget(self.search_field)
        filters_layout.addWidget(self.filter_list)

        close_buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(packages_box)
        layout.addWidget(filters_box, 1)
        layout.addWidget(close_buttons)
        self.refresh()

    def refresh(self):
        for package_kind, (status_label, action_button) in self.package_widgets.items():
            installed_path = filters.plugin_path(package_kind)
            installed_by_system = (package_kind != "swh" and installed_path is not None
                                   and installed_path.parent != filters.LOCAL)
            status_label.setText("Not installed" if installed_path is None else
                                 "Installed by system" if installed_by_system else "Installed")
            action_button.setText("Install" if installed_path is None else "Uninstall")
            action_button.setVisible(not installed_by_system)

        enabled_kinds = self.manager.store.data["enabled_filters"]
        self.filter_list.blockSignals(True)
        self.filter_list.clear()
        for kind, (title, _) in filters.FILTERS.items():
            missing_plugin = kind in filters.PLUGINS and filters.plugin_path(kind) is None
            missing_gate = kind == "noisegate" and not filters.gate_available()
            if missing_plugin or missing_gate:
                continue
            list_item = QListWidgetItem(title)
            list_item.setData(Qt.ItemDataRole.UserRole, kind)
            list_item.setFlags(list_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            list_item.setCheckState(Qt.CheckState.Checked if kind in enabled_kinds else Qt.CheckState.Unchecked)
            self.filter_list.addItem(list_item)
        self.filter_list.blockSignals(False)
        self.show_matches(self.search_field.text())

    def show_matches(self, search_text):
        for row in range(self.filter_list.count()):
            list_item = self.filter_list.item(row)
            list_item.setHidden(search_text.casefold() not in list_item.text().casefold())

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
            uses_system_package = package_kind == "swh"
            removed_kinds = {package_kind}
            if uses_system_package:
                removed_kinds = {kind for kind in filters.PLUGINS if kind.startswith("swh_")}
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

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        failure = None
        try:
            if installing:
                filters.download_plugin(package_kind)
                enabled_kinds = set(self.manager.store.data["enabled_filters"]) | set(familiar_kinds)
                self.manager.store.set_setting("enabled_filters", sorted(enabled_kinds))
            else:
                for item_id, chain in previous_chains.items():
                    remaining_chain = [entry for entry in chain if entry["type"] not in removed_kinds]
                    self.manager.set_filters(item_id, remaining_chain, None)
                filters.uninstall_plugin(package_kind)
        except Exception as error:
            failure = str(getattr(error, "stderr", None) or error)
            for item_id, chain in previous_chains.items():
                try:
                    self.manager.set_filters(item_id, chain, None)
                except (OSError, RuntimeError, subprocess.SubprocessError) as restore_error:
                    failure += f"\nCould not restore filters: {restore_error}"
        finally:
            QApplication.restoreOverrideCursor()
        self.refresh()
        if failure:
            QMessageBox.warning(self, "Install failed" if installing else "Uninstall failed", failure)