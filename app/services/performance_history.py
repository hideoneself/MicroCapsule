"""One host resource sample per minute, with a rolling 24-hour retention."""

import datetime

from app.database import utcnow
from app.models.operations_history import PerformanceSample
from app.services.system_cpu import SystemCpuSampler

_history_cpu = SystemCpuSampler()


def system_memory_stats():
    values = {}
    try:
        with open("/proc/meminfo", encoding="ascii") as source:
            for line in source:
                key, _, value = line.partition(":")
                if key in {"MemTotal", "MemAvailable"}:
                    values[key] = int(value.split()[0]) // 1024
    except (OSError, ValueError):
        values = {}
    total = values.get("MemTotal", 0)
    available = min(total, values.get("MemAvailable", 0))
    return {"total_mb": total, "available_mb": available, "used_mb": total - available}


def record_performance_sample(db):
    now = utcnow().replace(second=0, microsecond=0, tzinfo=None)
    if db.get(PerformanceSample, now) is not None:
        return
    memory = system_memory_stats()
    usage = round(100 * memory["used_mb"] / memory["total_mb"], 1) if memory["total_mb"] else None
    db.add(PerformanceSample(sampled_at=now, cpu_percent=_history_cpu.sample(), memory_percent=usage))
    db.query(PerformanceSample).filter(
        PerformanceSample.sampled_at < now - datetime.timedelta(hours=24)
    ).delete(synchronize_session=False)
    db.commit()


def performance_history(db):
    now = utcnow().replace(tzinfo=None)
    cutoff = now - datetime.timedelta(hours=24)
    samples = (db.query(PerformanceSample).filter(PerformanceSample.sampled_at >= cutoff)
               .order_by(PerformanceSample.sampled_at).limit(1441).all())
    buckets = [([], []) for _ in range(48)]
    for sample in samples:
        index = min(47, int((sample.sampled_at - cutoff).total_seconds() // 1800))
        cpu, memory = buckets[index]
        if sample.cpu_percent is not None:
            cpu.append(sample.cpu_percent)
        if sample.memory_percent is not None:
            memory.append(sample.memory_percent)

    def average(values):
        return round(sum(values) / len(values), 1) if values else None

    return [{"start": (cutoff + datetime.timedelta(minutes=30 * index)).isoformat() + "Z",
             "cpu": average(cpu), "memory": average(memory)} for index, (cpu, memory) in enumerate(buckets)]
