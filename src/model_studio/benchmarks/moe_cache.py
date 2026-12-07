"""One measured adjustment to a GPU expert cache explicitly set by a runtime profile."""
from dataclasses import replace
from math import isfinite


_FLAG = "--moe-cache-mib"
_STEP = 256
_MIB = 1024 ** 2


def _cache_argument(args):
    matches = [index for index, arg in enumerate(args) if arg == _FLAG or arg.startswith(_FLAG + "=")]
    if len(matches) != 1:
        return None
    index = matches[0]
    prefix = _FLAG + "=" if args[index] != _FLAG else ""
    if not prefix:
        index += 1
    value = args[index][len(prefix):] if index < len(args) else ""
    if not (value.isascii() and value.isdecimal() and len(value) <= 10):
        return None
    mib = int(value)
    return (index, prefix, mib) if 0 < mib <= 2_147_483_647 else None


def expert_cache_mib(args):
    setting = _cache_argument(args)
    return setting[2] if setting else None


def with_expert_cache_mib(args, mib):
    """Change only the value of one existing, unambiguous cache argument."""
    args = tuple(args)
    setting = _cache_argument(args)
    if setting is None or type(mib) is not int or not 0 < mib <= 2_147_483_647:
        return args
    index, prefix, _ = setting
    return (*args[:index], f"{prefix}{mib}", *args[index + 1:])


def _positive_number(value):
    return type(value) in (float, int) and isfinite(value) and value > 0


def expert_cache_observed(args, rows, baseline=None):
    """Confirm an actual GPU cache near the requested size in the model's startup log."""
    requested = expert_cache_mib(args)
    if requested is None or not rows or len(rows) != 1:
        return False
    row = rows[0]
    actual = row.get("capacity_mib")
    device = row.get("device") or ""
    if (not _positive_number(actual) or not device.startswith(("CUDA", "ROCm", "Vulkan", "Metal", "SYCL"))
            or device.endswith("_Host") or not 0 <= requested - actual <= min(_STEP, requested / 10)):
        return False
    if baseline:
        if len(baseline) != 1 or baseline[0].get("device") != device:
            return False
        previous = baseline[0].get("capacity_mib")
        if not _positive_number(previous):
            return False
        delta = (actual - previous) if requested > previous else (previous - actual)
        return delta >= _STEP
    return True


def expert_cache_variant(config, *, telemetry=None, observed=None, allocation_failed=False):
    """Return one smaller recovery setting or one bounded increase with observed VRAM headroom."""
    if config.backend != "llama.cpp" or not config.managed or config.gpu_layers == 0:
        return None
    current = expert_cache_mib(config.extra_args)
    if current is None:
        return None
    if allocation_failed:
        if current < 2 * _STEP:
            return None
        return replace(config, extra_args=with_expert_cache_mib(config.extra_args, current // (2 * _STEP) * _STEP))

    gpus = (telemetry or {}).get("gpus") or []
    # CUDA's ordinal can be remapped. One visible NVIDIA GPU and one CUDA cache
    # are the only mapping this sampler can establish without assumptions.
    if len(gpus) != 1 or not expert_cache_observed(config.extra_args, observed):
        return None
    cache, gpu = observed[0], gpus[0]
    used, total = gpu.get("used_bytes"), gpu.get("total_bytes")
    host = cache.get("host_experts_mib")
    if (cache.get("device") != "CUDA0" or not gpu.get("name") or not _positive_number(host)
            or not _positive_number(used) or not _positive_number(total) or used >= total):
        return None
    spare = (total - used) / _MIB - max(1024, total / (_MIB * 10))
    growth = int(min(spare, 1024, current / 4, host - current) // _STEP) * _STEP
    if growth < 2 * _STEP:
        return None
    return replace(config, extra_args=with_expert_cache_mib(config.extra_args, current + growth))
