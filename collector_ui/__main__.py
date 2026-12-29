"""python -m collector_ui [--profiles DIR] [--root DIR] [--profile FILE]"""
import argparse
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .main_window import MainWindow
from .theme import apply_app_theme
from .usb_permissions import maybe_prompt_usb_permissions


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="collector-gui")
    parser.add_argument("--profiles", default="profiles", help="directory with profile *.json")
    parser.add_argument("--root", default="captures", help="where episodes are saved")
    parser.add_argument("--profile", help="profile file to select at start")
    args, qt_args = parser.parse_known_args(argv)
    app = QApplication([sys.argv[0], *qt_args])
    apply_app_theme(app)
    window = MainWindow(profiles_dir=args.profiles, root=args.root, profile=args.profile)
    window.show()
    QTimer.singleShot(250, lambda: maybe_prompt_usb_permissions(window))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
