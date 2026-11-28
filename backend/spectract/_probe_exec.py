"""Child-process entrypoint for sandboxed probe-test execution.

Runs inside a fresh process (`start_new_session=True`), applies OS resource limits safely
outside the parent FastAPI / ThreadPoolExecutor process, and invokes pytest on the probe file.
"""

from __future__ import annotations

import importlib.util
import platform
import resource
import sys


def _apply_limits(cpu_seconds: int = 10, max_file_bytes: int = 5 * 1024 * 1024) -> None:
    try:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 2))
    except (OSError, ValueError):
        pass
    try:
        resource.setrlimit(resource.RLIMIT_FSIZE, (max_file_bytes, max_file_bytes))
    except (OSError, ValueError):
        pass
    # On Linux, cap virtual address space (512 MB). On macOS, RLIMIT_AS breaks dyld/Python VM mappings.
    if platform.system() == "Linux":
        try:
            limit = 512 * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        except (OSError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    import pytest

    args = list(sys.argv[1:] if argv is None else argv)
    _apply_limits()

    extra: list[str] = []
    if importlib.util.find_spec("pytest_socket") is not None:
        extra.append("--disable-socket")
    if importlib.util.find_spec("pytest_timeout") is not None:
        extra.append("--timeout=5")

    return int(pytest.main([*extra, *args]))


if __name__ == "__main__":
    raise SystemExit(main())
