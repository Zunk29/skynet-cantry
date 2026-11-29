"""Native microphone controller; Docker communicates through the shared local folder."""

import threading
import time
from pathlib import Path

from .config import load_config
from .runtime import listen
from .storage import process_lock, read_json, write_json


def main():
    config = load_config(Path("audio-config.json"))
    root = Path(config.data_dir)
    request = root / "microphone-request.json"
    status = root / "microphone-status.json"
    state = {"state": "idle", "session_id": None, "error": None}
    stop = threading.Event()
    thread = None
    attempted = None

    def capture(settings):
        try:
            listen(
                settings,
                stop,
                console=False,
                on_state=lambda value: state.update(state=value),
            )
        except Exception as error:
            state.update(state="error", error=type(error).__name__)
        finally:
            if state["state"] != "error":
                state.update(state="idle")

    with process_lock(root / "microphone-bridge.lock"):
        while True:
            desired = read_json(request) if request.exists() else {}
            identifier = desired.get("session_id")
            if identifier != state["session_id"]:
                stop.set()
                if thread:
                    thread.join(timeout=5)
                    if thread.is_alive():
                        state.update(state="error", error="MicrophoneDidNotStop")
                        write_json(status, {**state, "heartbeat": time.time()})
                        time.sleep(1)
                        continue
                state.update(state="idle", session_id=identifier, error=None)
                attempted = None
            if identifier and attempted != identifier:
                attempted = identifier
                stop.clear()
                state.update(state="starting", error=None)
                settings = load_config(Path("audio-config.json")).model_copy(
                    update={
                        "shift_id": identifier,
                        "manager_external_id": desired["manager_external_id"],
                    }
                )
                thread = threading.Thread(target=capture, args=(settings,), daemon=True)
                thread.start()
            try:
                write_json(status, {**state, "heartbeat": time.time()})
            except PermissionError:
                # Keep the microphone alive; the next heartbeat retries the shared file.
                pass
            time.sleep(0.5)


if __name__ == "__main__":
    main()
