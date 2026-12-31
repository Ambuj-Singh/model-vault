import os
import platform
from functools import lru_cache

import psutil


@lru_cache(maxsize=1)
def devices():
    cpu = platform.processor() or platform.machine()
    gpus = []
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as k:
                cpu = winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
        except OSError:
            pass
        base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as cls:
                for index in range(winreg.QueryInfoKey(cls)[0]):
                    sub = winreg.EnumKey(cls, index)
                    if not sub.isdigit():
                        continue
                    try:
                        with winreg.OpenKey(cls, sub) as adapter:
                            name = winreg.QueryValueEx(adapter, "DriverDesc")[0]
                            try:
                                memory = winreg.QueryValueEx(
                                    adapter, "HardwareInformation.qwMemorySize"
                                )[0]
                                if isinstance(memory, bytes):
                                    memory = int.from_bytes(memory, "little")
                            except OSError:
                                memory = None
                            if name not in [g["name"] for g in gpus]:
                                gpus.append({"name": name, "vram": memory})
                    except OSError:
                        continue
        except OSError:
            pass
    return cpu, gpus


def estimate(record):
    ram = psutil.virtual_memory()
    weights = record["size"]
    context = record.get("context")
    tokens = min(4096, context) if isinstance(context, int) and context > 0 else 4096
    layers = record.get("layers")
    kv_width = record.get("kv_width")
    kv = (
        2 * 2 * tokens * layers * kv_width
        if isinstance(layers, int) and isinstance(kv_width, int)
        else 1024**3
    )
    minimum = int(weights * 1.10) + kv
    recommended = int(weights * 1.25) + kv + 1024**3
    _, gpus = devices()
    dedicated = max([g["vram"] or 0 for g in gpus], default=0)
    result = (
        "Likely suitable"
        if ram.available >= recommended or dedicated >= recommended
        else "May require offloading or reduced context"
        if ram.total + dedicated >= minimum
        else "Likely insufficient memory"
    )
    if record.get("status") != "Available" or record.get("integrity", "").startswith(
        "Invalid"
    ):
        result = "Insufficient information"
    return {
        "estimated_min_ram": minimum,
        "estimated_recommended_ram": recommended,
        "estimated_vram": minimum,
        "compatibility": result,
        "cpu_feasibility": "Memory estimate only: "
        + ("fits" if ram.available >= minimum else "limited"),
        "gpu_feasibility": (
            "Likely fits dedicated memory"
            if dedicated >= minimum
            else "May need partial offloading"
            if dedicated
            else "Unknown"
        ),
        "estimate_basis": f"Weight bytes + runtime overhead + KV cache at {tokens} tokens. "
        + (
            "Architecture-derived KV size."
            if isinstance(layers, int) and isinstance(kv_width, int)
            else "Assumed 1 GiB KV allowance."
        ),
    }
