import sys
import sqlite3
import signal
import tempfile
from pathlib import Path

from PySide6.QtCore import QLockFile, QStandardPaths, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from app.db import State
from app.window import Window


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("MODEL VAULT")
    if "--self-test" in sys.argv:
        import subprocess

        from huggingface_hub import HfApi, hf_hub_url
        from keyring.backends.Windows import WinVaultKeyring

        from app.multipart import UTILITY
        from app.storage import initialize

        subprocess.run(
            [str(UTILITY), "--help"],
            cwd=UTILITY.parent,
            capture_output=True,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            db = State(directory / "state")
            db.set("boot", False)
            root = directory / "AI_MODEL_VAULT"
            initialize(root)
            window = Window(db)
            window.choose(root)
            window.show()
            HfApi(token=False)
            WinVaultKeyring()
            assert hf_hub_url("example/test", "model.gguf").startswith("https://")
            QTimer.singleShot(1800, window.close)
            code = app.exec()
            return code or int(not (root / "index.json").exists())
    directory = Path(
        QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)
    )
    try:
        db = State(directory)
    except (OSError, sqlite3.Error, ValueError) as exc:
        QMessageBox.critical(
            None, "MODEL VAULT", f"Cannot open local state in {directory}.\n{exc}"
        )
        return 1
    lock = QLockFile(str(directory / "instance.lock"))
    if not lock.tryLock(0):
        QMessageBox.information(None, "MODEL VAULT", "MODEL VAULT is already running.")
        return 0
    window = Window(db)

    def report(kind, exc, tb):
        if isinstance(exc, KeyboardInterrupt):
            window.close()
            return
        text = (
            "This destination is already in the queue."
            if isinstance(exc, sqlite3.IntegrityError)
            else str(exc)
        )
        window.notice(text)

    sys.excepthook = report
    signal.signal(signal.SIGINT, lambda *_: QTimer.singleShot(0, window.close))
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
