import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from drive_app.config import configurar_logging
from drive_app.ui import DriveApp


def main() -> None:
    logger = configurar_logging()

    def _excepthook(exc_type, exc_value, exc_tb):
        logger.critical(
            "Error no controlado en la aplicación",
            exc_info=(exc_type, exc_value, exc_tb),
        )

    sys.excepthook = _excepthook

    app = DriveApp()
    app.mainloop()


if __name__ == "__main__":
    main()
