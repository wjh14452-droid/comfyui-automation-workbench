"""R52 staged H3 compatibility constants and status."""
MAX_IMAGE_REFERENCES = 6
MAX_AUDIO_REFERENCES = 3
MARKER = "failed_sampling_recovery"
KEY = "recovery_sample_prompt_id"
DEFAULT_HOST_MEMORY_GIB = 8
class UpstreamPending(RuntimeError): pass
class MemoryUnavailable(RuntimeError): pass
def memory_target(settings):
    value = float(settings.get("host_memory_target_gib", DEFAULT_HOST_MEMORY_GIB))
    if not 4 <= value <= 256:
        raise ValueError("内存目标应为 4 至 256 GiB")
    return value

# Windows reports available physical memory, pagefile use and available
# system commit separately. Spare RAM does not guarantee a new allocation.
PAGEFILE_LIMIT_GIB = 8
COMMIT_WARNING_GIB = 6.0
COMMIT_HARD_GIB = 4.0
COMMIT_CONFIRM_SECONDS = 2.0


def commit_floor_gib(ram, page_used, ram_floor):
    """Only spend the warning margin when both other counters are healthy."""
    if ram >= max(16.0, ram_floor + 8.0) and page_used <= 3.0:
        return 4.75
    return COMMIT_WARNING_GIB


def h3_headroom_gib(available_commit, confirmed_stops, vram_gib):
    """Extra VRAM to leave unallocated by the Windows dynamic model loader."""
    if available_commit is None or vram_gib <= 0:
        return 0.0
    # Keep the default loader on unconstrained machines. On Windows, graphics
    # allocations can also consume commit while model weights are staged.
    base = (0.0 if available_commit >= 21 else
            2.0 if available_commit >= 18 else
            2.75 if available_commit >= 16 else 3.5)
    if confirmed_stops >= 3:
        base = max(base, 4.5)
    elif confirmed_stops:
        base = max(base, 3.5)
    # Smaller cards must retain most of their VRAM for activations.
    return min(base, int(vram_gib * 0.30 * 4) / 4)
