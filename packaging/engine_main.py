"""Entry point of the packaged engine (entryloc-engine.exe), started by the Entryloc app.

Same as `python -m ca_ai serve`, plus what a windowless, frozen program needs:
- data lives in CA_AI_DATA_DIR (the app sets it), else %LOCALAPPDATA%\\Entryloc\\data;
- output goes to <data>\\engine.log, since there is no console;
- the user guide and help text come from inside the program (Ask Entryloc answers from them).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def _exit_with_app() -> None:
    """When the app that started us goes away (closed, crashed or killed), stop too, so no engine is left running."""
    pid = os.environ.get("ENTRYLOC_APP_PID", "")
    if not pid.isdigit() or sys.platform != "win32":
        return
    import ctypes
    import threading

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
    if not handle:
        return

    def wait() -> None:
        kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)  # INFINITE
        os._exit(0)

    threading.Thread(target=wait, daemon=True, name="exit-with-app").start()


def main() -> int:
    data = Path(os.environ.get("CA_AI_DATA_DIR") or
                Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Entryloc" / "data")
    data.mkdir(parents=True, exist_ok=True)
    os.environ["CA_AI_DATA_DIR"] = str(data)
    if sys.stdout is None or sys.stderr is None or getattr(sys, "frozen", False):
        log = open(data / "engine.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - lives as long as the engine
        sys.stdout = sys.stderr = log
    bundle = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    guide = bundle / "docs" / "USER_GUIDE.md"
    if guide.exists():
        os.environ.setdefault("CA_AI_USER_GUIDE", str(guide))
    _exit_with_app()
    from ca_ai.__main__ import main as ca_ai_main
    return ca_ai_main(["serve", *sys.argv[1:]])  # e.g. --port 8799 for a test run


if __name__ == "__main__":
    sys.exit(main())
