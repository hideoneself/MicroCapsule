"""Sample aggregate Linux CPU usage without sleeping in a request."""

from pathlib import Path
from threading import Lock


class SystemCpuSampler:
    def __init__(self, stat_path: Path = Path("/proc/stat")):
        self.stat_path = stat_path
        self._lock = Lock()
        self._previous = None
        self._percent = None

    def sample(self) -> float | None:
        with self._lock:
            try:
                with self.stat_path.open(encoding="ascii") as source:
                    label, *values = source.readline().split()
                # Guest ticks are already included in user and nice.
                ticks = [int(value) for value in values[:8]]
                if label != "cpu" or len(ticks) < 4 or min(ticks) < 0:
                    raise ValueError("Invalid aggregate CPU counters")
                current = sum(ticks), sum(ticks[3:5])
            except (OSError, ValueError):
                self._previous = None
                self._percent = None
                return None

            previous = self._previous
            self._previous = current
            if previous is None or current[0] < previous[0]:
                self._percent = None
            elif current[0] > previous[0]:
                elapsed = current[0] - previous[0]
                idle = current[1] - previous[1]
                busy = max(0, min(elapsed, elapsed - idle))
                self._percent = round(100 * busy / elapsed, 1)
            return self._percent


system_cpu = SystemCpuSampler()
