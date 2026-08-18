
import sys
from PySide6.QtWidgets import QApplication
from app import MainWindow

APP_NAME = "Unix-Tx"
ORG_NAME = "SAA"

def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(ORG_NAME)
    app.setStyle("Fusion")

    window = MainWindow()
    window.show()

    sys.exit(app.exec())

if __name__ == "__main__":
    main()
