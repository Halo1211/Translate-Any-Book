"""Hardware scan for Translate Any Book (TAB).

Read-only: standard library only, installs nothing, changes nothing and never raises. Every value that cannot be
measured is None, so callers never need to special-case a platform. Memory sizes are "GB" as operating systems
report them (2**30 bytes).
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

GB = 1024 ** 3
MIN_RAM_GB = 8            # below this: potato
COMFY_RAM_GB = 16         # at or above this: balanced
MIN_VRAM_GB = 8           # a graphics card with this much memory can run local AI models
# Memory is sold in whole gigabytes but the system keeps a slice for itself (an "8 GB" computer may report 7.6 GB,
# an "8 GB" card reports 8188 MiB). Without this allowance every such machine would land one class too low.
_RAM_SLACK_GB = 0.5
_VRAM_SLACK_GB = 0.25
LOCAL_GPU_VENDORS = ("nvidia", "amd", "apple")
_GPU_CLASS_KEY = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
_POWERSHELL_GPUS = "Get-CimInstance Win32_VideoController | Select Name,AdapterRAM | ConvertTo-Json"
_CREATE_NO_WINDOW = 0x08000000     # Windows: do not flash a console window when TAB is started from a GUI
_UINT32_ALMOST_MAX = 2 ** 32 - 2 ** 28   # AdapterRAM cannot hold more than 4 GB; larger cards report this ceiling


# --------------------------------------------------------------------------------------------- helpers
def _safe(fn, default=None, *args):
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001 - a scan must never fail
        return default


def _run(argv: list[str], timeout: float) -> subprocess.CompletedProcess:
    kw = {"creationflags": _CREATE_NO_WINDOW} if os.name == "nt" else {}
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, **kw)


def _int(value) -> int | None:
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        try:
            n = int(float(value))
        except (TypeError, ValueError, OverflowError):
            return None
    return n if n >= 0 else None


def _gb(num_bytes) -> float | None:
    n = _int(num_bytes)
    return round(n / GB, 1) if n else None


def _vendor(name: str) -> str | None:
    n = " " + (name or "").lower() + " "
    if any(k in n for k in ("nvidia", "geforce", "quadro", "rtx", "gtx", "tesla")):
        return "nvidia"
    if any(k in n for k in ("amd", "radeon", "firepro", "firegl")) or " ati " in n:
        return "amd"
    if "apple" in n:
        return "apple"
    if "intel" in n or " arc " in n:
        return "intel"
    return None


# -------------------------------------------------------------------------------------------------- cpu
def _os_name() -> str | None:
    system = platform.system()
    return {"Darwin": "macOS"}.get(system, system or None)


def _arch() -> str | None:
    return platform.machine() or None


def _cpu_cores() -> int | None:
    return os.cpu_count()


# -------------------------------------------------------------------------------------------------- ram
def _ram_linux(meminfo: str = "/proc/meminfo") -> tuple[float | None, float | None]:
    info: dict[str, int] = {}
    with open(meminfo, encoding="utf-8", errors="replace") as f:
        for line in f:
            key, _, rest = line.partition(":")
            parts = rest.split()
            if parts:
                info[key.strip()] = _int(parts[0])            # values are in kB
    total, avail = info.get("MemTotal"), info.get("MemAvailable")
    if avail is None:                                         # very old kernels: approximate
        avail = sum(info.get(k) or 0 for k in ("MemFree", "Buffers", "Cached"))
    return (_gb(total * 1024) if total else None), (_gb(avail * 1024) if avail else None)


def _ram_macos() -> tuple[float | None, float | None]:
    total = _int(_run(["sysctl", "-n", "hw.memsize"], 5).stdout)
    avail = None
    try:
        out = _run(["vm_stat"], 5).stdout
        pages = {k.lower(): int(v) for k, v in re.findall(r"^Pages ([A-Za-z ]+?):\s+(\d+)\.", out, re.M)}
        m = re.search(r"page size of (\d+) bytes", out)
        size = int(m.group(1)) if m else (_int(_run(["sysctl", "-n", "hw.pagesize"], 5).stdout) or 4096)
        avail = sum(pages.get(k, 0) for k in ("free", "inactive", "speculative")) * size
    except Exception:  # noqa: BLE001
        avail = None
    return _gb(total), _gb(avail)


def _ram_windows() -> tuple[float | None, float | None]:
    import ctypes
    import ctypes.wintypes as w

    class _MemoryStatusEx(ctypes.Structure):
        _fields_ = [("dwLength", w.DWORD), ("dwMemoryLoad", w.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    fn = ctypes.windll.kernel32.GlobalMemoryStatusEx
    fn.argtypes, fn.restype = [ctypes.POINTER(_MemoryStatusEx)], w.BOOL
    st = _MemoryStatusEx()
    st.dwLength = ctypes.sizeof(_MemoryStatusEx)
    if not fn(ctypes.byref(st)):
        return None, None
    return _gb(st.ullTotalPhys), _gb(st.ullAvailPhys)


def _ram_sysconf() -> tuple[float | None, None]:
    return _gb(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")), None


def _ram() -> tuple[float | None, float | None]:
    system = platform.system()
    fn = {"Windows": _ram_windows, "Linux": _ram_linux, "Darwin": _ram_macos}.get(system)
    total, avail = _safe(fn, (None, None)) if fn else (None, None)
    if total is None and system != "Windows":
        total = _ram_sysconf()[0]            # other Unix-like systems, or /proc not available
    return total, avail


# -------------------------------------------------------------------------------------------------- gpus
def _nvidia_gpus() -> list[dict]:
    r = _run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"], 5)
    if r.returncode != 0:
        return []
    gpus = []
    for line in r.stdout.splitlines():
        name, _, mem = line.rpartition(",")
        mib = _int(mem)
        if name.strip():
            gpus.append({"name": name.strip(), "vram_gb": _gb(mib * 1024 * 1024) if mib else None,
                         "vendor": _vendor(name) or "nvidia"})
    return gpus


def _windows_vram_registry() -> dict[str, int]:
    """True video memory per adapter from the display-driver registry class (name -> bytes)."""
    import winreg

    out: dict[str, int] = {}
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _GPU_CLASS_KEY) as key:
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(key, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(key, sub) as sk:
                    desc = str(winreg.QueryValueEx(sk, "DriverDesc")[0]).strip().casefold()
                    size = winreg.QueryValueEx(sk, "HardwareInformation.qwMemorySize")[0]
            except OSError:
                continue
            if desc and isinstance(size, int) and size > 0:
                out[desc] = size
    return out


def _windows_gpus() -> list[dict]:
    r = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _POWERSHELL_GPUS], 20)
    data = json.loads(r.stdout.lstrip("\ufeff") or "null")
    items = [data] if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    vram = _safe(_windows_vram_registry, {})
    gpus = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name") or "").strip()
        if not name:
            continue
        size = vram.get(name.casefold())
        if size is None:
            size = _int(item.get("AdapterRAM"))
            if size is not None and size >= _UINT32_ALMOST_MAX:
                size = None                       # 4 GB or more: WMI cannot tell how much
        gpus.append({"name": name, "vram_gb": _gb(size), "vendor": _vendor(name)})
    return gpus


def _gpus(ram_total_gb: float | None) -> list[dict]:
    gpus = _safe(_nvidia_gpus, [])
    if gpus:
        return gpus
    system = platform.system()
    if system == "Windows":
        return _safe(_windows_gpus, [])
    if system == "Darwin":                        # Apple Silicon: the graphics chip shares the computer's memory
        return [{"name": "Apple GPU (shared memory)", "vram_gb": ram_total_gb, "vendor": "apple"}]
    return []


# ---------------------------------------------------------------------------------------------- profile
def suggest_profile(ram_total_gb: float | None, gpus: list[dict] | None) -> tuple[str, str]:
    """Pick a profile from the measured hardware. Returns (profile, one plain-English sentence)."""
    capable = [g for g in (gpus or []) if isinstance(g, dict)
               and g.get("vendor") in LOCAL_GPU_VENDORS
               and (g.get("vram_gb") or 0) >= MIN_VRAM_GB - _VRAM_SLACK_GB]
    if ram_total_gb is not None and ram_total_gb < MIN_RAM_GB - _RAM_SLACK_GB:
        return "potato", (f"This computer has {ram_total_gb:g} GB of memory, which is less than 8 GB, "
                          "so TAB works slowly with one small piece at a time.")
    if capable:
        card = capable[0]
        return "local_gpu", (f"This computer has a graphics card with 8 GB or more memory ({card.get('name')}), "
                             "so it can run free AI models on its own with Ollama (this is only a suggestion).")
    if ram_total_gb is not None and ram_total_gb >= COMFY_RAM_GB - _RAM_SLACK_GB:
        return "balanced", (f"This computer has {ram_total_gb:g} GB of memory, so TAB can translate several "
                            "pieces of the book at the same time.")
    if ram_total_gb is None:
        return "economy", "TAB could not measure this computer's memory, so it chose the middle setting to be safe."
    return "economy", (f"This computer has {ram_total_gb:g} GB of memory, so TAB translates two pieces of the "
                       "book at a time.")


# -------------------------------------------------------------------------------------------------- scan
def _disk_free_gb() -> float | None:
    return _gb(shutil.disk_usage(Path.cwd()).free)


def scan() -> dict:
    """Describe this computer. Never raises; unknown values are None."""
    ram_total, ram_available = _safe(_ram, (None, None))
    gpus = _safe(_gpus, [], ram_total)
    profile, why = _safe(suggest_profile, ("economy", "TAB could not describe this computer."), ram_total, gpus)
    return {
        "os": _safe(_os_name),
        "arch": _safe(_arch),
        "cpu_cores": _safe(_cpu_cores),
        "ram_total_gb": ram_total,
        "ram_available_gb": ram_available,
        "gpus": gpus,
        "disk_free_gb": _safe(_disk_free_gb),
        "suggested_profile": profile,
        "why": why,
    }
