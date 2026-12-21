import sys

from PySide6.QtWidgets import QApplication

from main_window import MainWindow
from pipewire_manager import PipewireManager

application = QApplication(sys.argv)
pipewire_manager = PipewireManager()
main_window = MainWindow(pipewire_manager)
application.aboutToQuit.connect(pipewire_manager.close)
main_window.show()
sys.exit(application.exec())