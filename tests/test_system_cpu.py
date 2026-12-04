from app.services.system_cpu import SystemCpuSampler


def test_cpu_uses_deltas_without_counting_guest_ticks_twice(tmp_path):
    stat = tmp_path / "stat"
    sampler = SystemCpuSampler(stat)
    stat.write_text("cpu  100 10 30 800 20 5 5 0 40 2\n")
    assert sampler.sample() is None
    stat.write_text("cpu  120 10 40 860 30 5 5 0 60 2\n")
    assert sampler.sample() == 30.0
    assert sampler.sample() == 30.0


def test_cpu_recovers_after_unavailable_or_reset_counters(tmp_path):
    stat = tmp_path / "stat"
    sampler = SystemCpuSampler(stat)
    assert sampler.sample() is None
    stat.write_text("cpu malformed\n")
    assert sampler.sample() is None
    stat.write_text("cpu 100 0 0 100\n")
    assert sampler.sample() is None
    stat.write_text("cpu 1 0 0 1\n")
    assert sampler.sample() is None
    stat.write_text("cpu 1 0 0 9\n")
    assert sampler.sample() == 0.0
