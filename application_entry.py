import sys
from pathlib import Path

from PySide6.QtCore import QStandardPaths

from store import write_file

APPLICATION_ID = "io.github.SamiraUrzua.PipeMixer"
APPLICATION_ENTRY_NAME = f"{APPLICATION_ID}.desktop"


def quoted_launch_command(*arguments):
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command.append(str(Path(__file__).resolve().with_name("main.py")))
    return " ".join(f'"{argument}"' for argument in (*command, *arguments))


def is_application_entry_installed():
    return bool(
        QStandardPaths.locate(QStandardPaths.StandardLocation.ApplicationsLocation, APPLICATION_ENTRY_NAME)
    )


def install_application_entry():
    """Adds PipeMixer to the applications menu, unless a package already did, and tells if anything changed."""
    applications_directory = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.ApplicationsLocation)
    entry_path = Path(applications_directory) / APPLICATION_ENTRY_NAME
    if not entry_path.exists() and is_application_entry_installed():
        return False

    entry = (
        "[Desktop Entry]\nType=Application\nName=PipeMixer\nComment=Manage your audio\n"
        f"Exec={quoted_launch_command()}\nIcon={APPLICATION_ID}\nCategories=AudioVideo;Audio;Mixer;\n"
    )
    if entry_path.exists() and entry_path.read_text() == entry:
        return False

    data_directory = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
    icon_path = Path(data_directory) / "icons" / "hicolor" / "scalable" / "apps" / f"{APPLICATION_ID}.svg"
    write_file(icon_path, (Path(__file__).with_name("icons") / "logo.svg").read_bytes())
    write_file(entry_path, entry)
    return True
