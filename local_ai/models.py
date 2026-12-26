"""Installed-model catalog and the saved next-launch model choice.

The choice lives in a small JSON file beside the SQLite database in the local
data folder. Choosing a model never touches projects, documents or memory.
It takes effect the next time "Start Jason Local AI.cmd" runs.

Model folder: the folder saved in the app, otherwise APPv3's runtime folder
(LAI_RUNTIME_DIR, default "Desktop/LOCAL AI"). With nothing chosen yet, the
launcher uses APPv3's default Qwen file in that folder.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import struct
import threading
import time


SETTINGS_FILE = "model-settings.json"
SETTINGS_FORMAT = "lai-model-settings-v1"
GGUF_MAGIC = b"GGUF"
KNOWN_GGUF_VERSIONS = (2, 3)
# Above this the file is unlikely to fit entirely in 8 GB of GPU memory with context.
LARGE_FOR_GPU_BYTES = 7_000_000_000
MAX_LISTED = 200
_SPLIT = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.IGNORECASE)
_SCALAR_SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
_HEADER_BUDGET = 16_000_000
DEFAULT_MODEL = "Qwen3.5-4B-Q4_K_M.gguf"
# Working memory (llama.cpp --ctx-size) offered in the app. The first is APPv3's verified value.
CONTEXT_SIZES = (4096, 8192, 16384)
# The app's HTTP threads and the launcher share one process; serialize read-modify-write.
_SETTINGS_LOCK = threading.RLock()
_LOCK_SECONDS = 10


@contextmanager
def _cross_process_lock(path: Path):
    """Serialize settings read-modify-write across processes via a lock file."""
    lock = path.with_name(path.name + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + _LOCK_SECONDS
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if time.monotonic() >= deadline:
                try:
                    lock.unlink()
                except OSError:
                    pass
                continue
            time.sleep(0.05)
        else:
            os.close(fd)
            break
    try:
        yield
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


def default_runtime_dir() -> Path:
    return Path(os.getenv("LAI_RUNTIME_DIR") or (Path.home() / "Desktop" / "LOCAL AI"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ModelChoiceError(ValueError):
    pass


def _read_exact(handle, count: int) -> bytes:
    data = handle.read(count)
    if len(data) != count:
        raise EOFError
    return data


def _read_string(handle) -> str:
    (length,) = struct.unpack("<Q", _read_exact(handle, 8))
    if length > 1_000_000:
        raise ValueError("unreasonable string length")
    return _read_exact(handle, length).decode("utf-8", "replace")


def _skip_value(handle, value_type: int) -> None:
    if value_type in _SCALAR_SIZES:
        _read_exact(handle, _SCALAR_SIZES[value_type])
    elif value_type == 8:
        _read_string(handle)
    elif value_type == 9:
        (item_type,) = struct.unpack("<I", _read_exact(handle, 4))
        (count,) = struct.unpack("<Q", _read_exact(handle, 8))
        if item_type in _SCALAR_SIZES:
            handle.seek(_SCALAR_SIZES[item_type] * count, os.SEEK_CUR)
        else:
            for _ in range(count):
                _skip_value(handle, item_type)
                if handle.tell() > _HEADER_BUDGET:
                    raise OverflowError
    else:
        raise ValueError(f"unknown metadata type {value_type}")


def inspect_gguf(path: Path) -> dict:
    """Read only the GGUF header. Returns {'problem': None|str, 'architecture', 'name', 'version'}."""
    info = {"problem": None, "architecture": "", "name": "", "version": None}
    try:
        with open(path, "rb") as handle:
            magic = handle.read(4)
            if magic != GGUF_MAGIC:
                info["problem"] = "is not a GGUF model file. It may be incomplete or in a different format."
                return info
            (version,) = struct.unpack("<I", _read_exact(handle, 4))
            info["version"] = version
            if version not in KNOWN_GGUF_VERSIONS:
                info["problem"] = f"uses GGUF version {version}, which this check does not recognize."
                return info
            _tensors, kv_count = struct.unpack("<QQ", _read_exact(handle, 16))
            for _ in range(min(kv_count, 10_000)):
                key = _read_string(handle)
                (value_type,) = struct.unpack("<I", _read_exact(handle, 4))
                if key in ("general.architecture", "general.name") and value_type == 8:
                    info[key.split(".")[1]] = _read_string(handle)
                else:
                    _skip_value(handle, value_type)
                if info["architecture"] and info["name"]:
                    break
                if handle.tell() > _HEADER_BUDGET:
                    break
    except EOFError:
        info["problem"] = "appears incomplete. The download may not have finished."
        return info
    except OverflowError:
        pass
    except (OSError, ValueError, struct.error) as exc:
        info["problem"] = f"could not be read ({exc.__class__.__name__})."
        return info
    if not info["architecture"]:
        info["problem"] = "has no model architecture recorded, so llama.cpp is unlikely to load it."
    elif info["architecture"] == "clip":
        info["problem"] = "is a vision projector (mmproj), not a chat model."
    return info


class ModelCatalog:
    def __init__(self, settings_path: Path, default_dir: Path | None = None):
        self.path = Path(settings_path)
        self.default_dir = Path(default_dir) if default_dir else None

    # ---- settings file -------------------------------------------------
    def load(self, strict: bool = False) -> dict:
        """`strict` is for reads that are saved again: a file that is there but can't be opened raises instead of reading as empty."""
        try:
            for attempt in range(5):
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                    break
                except PermissionError:
                    # Windows: a virus scanner or editor can hold the file open for a moment.
                    if attempt == 4:
                        raise
                    time.sleep(0.1)
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError) as exc:
            if strict and isinstance(exc, OSError) and not isinstance(exc, FileNotFoundError):
                raise
            data = {}
        data["format"] = SETTINGS_FORMAT
        return data

    def save(self, data: dict) -> dict:
        with _SETTINGS_LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            data = {**data, "format": SETTINGS_FORMAT, "updated_at": _now()}
            temp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            for attempt in range(5):
                try:
                    os.replace(temp, self.path)
                    break
                except PermissionError:
                    # Windows: a virus scanner or editor can hold the file open for a moment.
                    if attempt == 4:
                        try:
                            temp.unlink()
                        except OSError:
                            pass
                        raise
                    time.sleep(0.1)
            return data

    def update(self, **changes) -> dict:
        with _SETTINGS_LOCK, _cross_process_lock(self.path):
            return self.save({**self.load(strict=True), **changes})

    def context_choice(self, data: dict | None = None) -> int:
        """Working memory for the next launch; APPv3's 4096 unless another offered size was saved."""
        size = (data or self.load()).get("ctx_size")
        return size if size in CONTEXT_SIZES and not isinstance(size, bool) else CONTEXT_SIZES[0]

    def set_context(self, size) -> dict:
        if isinstance(size, bool) or size not in CONTEXT_SIZES:
            raise ModelChoiceError("Choose one of the offered working-memory sizes.")
        return self.update(ctx_size=size)

    def next_choice(self, data: dict | None = None) -> str:
        """The saved choice, or APPv3's default Qwen file when nothing has been chosen."""
        data = data or self.load()
        return data.get("next_model") or DEFAULT_MODEL

    # ---- folder and files ---------------------------------------------
    def model_dir(self, data: dict | None = None) -> Path | None:
        folder = (data or self.load()).get("model_dir")
        if isinstance(folder, str) and folder:
            return Path(folder)
        return self.default_dir

    def set_model_dir(self, folder: str) -> dict:
        if not isinstance(folder, str) or not folder.strip() or len(folder) > 1000:
            raise ModelChoiceError("Enter the full path of your model folder.")
        path = Path(folder.strip().strip('"'))
        if not path.is_absolute():
            raise ModelChoiceError("Use the full folder path, for example D:\\LocalAI\\models.")
        if not path.is_dir():
            raise ModelChoiceError(f"No folder was found at {path}.")
        return self.update(model_dir=str(path))

    def resolve(self, name: str, data: dict | None = None) -> Path | None:
        folder = self.model_dir(data)
        if not folder or not isinstance(name, str) or not name:
            return None
        candidate = (folder / name).resolve()
        try:
            candidate.relative_to(folder.resolve())
        except ValueError:
            return None
        return candidate

    def describe_file(self, name: str, data: dict | None = None) -> dict:
        path = self.resolve(name, data)
        entry = {"file": name, "label": Path(name).name if name else "", "size_bytes": None,
                 "architecture": "", "model_name": "", "problem": None, "warning": None}
        if not name:
            entry["problem"] = "No model has been chosen."
            return entry
        if path is None:
            entry["problem"] = "is outside the model folder, or no model folder is set."
            return entry
        if not path.is_file():
            entry["problem"] = "was not found in the model folder. It may have been moved, renamed or deleted."
            return entry
        if path.suffix.lower() != ".gguf":
            entry["problem"] = "is not a .gguf file."
            return entry
        entry["size_bytes"] = path.stat().st_size
        split = _SPLIT.search(path.name)
        if split and split.group(1) != "00001":
            entry["problem"] = "is a later part of a split model. Choose the part ending -00001-of-....gguf."
            return entry
        if "mmproj" in path.name.lower():
            entry["problem"] = "is a vision projector (mmproj), not a chat model."
            return entry
        header = inspect_gguf(path)
        entry["architecture"] = header["architecture"]
        entry["model_name"] = header["name"]
        entry["problem"] = header["problem"]
        if not entry["problem"] and entry["size_bytes"] > LARGE_FOR_GPU_BYTES:
            entry["warning"] = ("is large for an 8 GB GPU. It may load slowly, run partly from system memory, "
                                "or fail to start.")
        return entry

    def installed(self, data: dict | None = None) -> list[dict]:
        data = data or self.load()
        folder = self.model_dir(data)
        if not folder or not folder.is_dir():
            return []
        found = []
        for path in sorted(folder.glob("*.gguf")) + sorted(folder.glob("*/*.gguf")):
            split = _SPLIT.search(path.name)
            if split and split.group(1) != "00001":
                continue
            found.append(path.relative_to(folder).as_posix())
            if len(found) >= MAX_LISTED:
                break
        return [self.describe_file(name, data) for name in found]

    # ---- choices --------------------------------------------------------
    def select(self, name: str) -> dict:
        if not isinstance(name, str) or not name.strip():
            raise ModelChoiceError("Choose an installed model.")
        name = name.strip()
        with _SETTINGS_LOCK:
            entry = self.describe_file(name)
            if entry["problem"]:
                raise ModelChoiceError(f"{entry['label'] or name} {entry['problem']}")
            return self.update(next_model=name)

    def working_history(self, data: dict | None = None) -> list[str]:
        data = data or self.load()
        history = [h for h in data.get("working_history", []) if isinstance(h, str) and h]
        last = data.get("last_working")
        if last and last not in history:
            history.insert(0, last)
        return history

    def revert_target(self, exclude: str | None = None, data: dict | None = None) -> str:
        """The most recent model that worked, other than `exclude` (default: the current choice)."""
        data = data or self.load()
        exclude = self.next_choice(data) if exclude is None else exclude
        for name in self.working_history(data):
            if name != exclude and not self.describe_file(name, data)["problem"]:
                return name
        return ""

    def revert(self) -> dict:
        with _SETTINGS_LOCK:
            target = self.revert_target()
            if not target:
                if self.working_history():
                    raise ModelChoiceError("No other model that has worked before is still available to switch back to.")
                raise ModelChoiceError("No model has started successfully yet, so there is nothing to switch back to.")
            return self.update(next_model=target)

    def mark_working(self, name: str) -> None:
        """Record that `name` loaded or replied. Keeps the five most recent working models."""
        if not name or not self.resolve(name) or not self.resolve(name).is_file():
            return
        with _SETTINGS_LOCK, _cross_process_lock(self.path):
            data = self.load(strict=True)
            history = self.working_history(data)
            if history[:1] != [name] or data.get("last_working") != name:
                history = [name] + [h for h in history if h != name]
                self.save({**data, "last_working": name, "working_history": history[:5], "last_working_at": _now()})

    def match_running(self, running_id: str, data: dict | None = None) -> str:
        """Map llama.cpp's reported model id (an alias or a path) to a file name in the folder."""
        if not running_id:
            return ""
        data = data or self.load()
        folder = self.model_dir(data)
        candidates = [name for name in (data.get("launched_model"), self.next_choice(data), data.get("last_working")) if name]
        if folder and folder.is_dir():
            candidates += [p.relative_to(folder).as_posix() for p in list(folder.glob("*.gguf")) + list(folder.glob("*/*.gguf"))]
        normalized = running_id.replace("\\", "/")
        for name in candidates:
            if normalized == name or normalized.endswith("/" + name) or Path(normalized).name == Path(name).name:
                return name
        return ""

    def status(self, running: dict, override_path: str = "") -> dict:
        data = self.load()
        running_file = self.match_running(running.get("id", ""), data) if running.get("ok") else ""
        next_name = self.next_choice(data)
        next_entry = self.describe_file(next_name, data)
        last = data.get("last_working", "")
        return {
            "running": {**running, "file": running_file,
                        "label": Path(running_file).name if running_file else Path(running.get("id", "").replace("\\", "/")).name},
            "next": next_entry,
            "next_differs": bool(next_name) and next_name != running_file,
            "last_working": last,
            "revert_to": self.revert_target(data=data),
            "last_launch": data.get("last_launch"),
            "model_dir": str(self.model_dir(data) or ""),
            "installed": self.installed(data),
            "override_path": override_path,
            "context_next": self.context_choice(data),
            "context_options": list(CONTEXT_SIZES),
        }
