"""Bounded numeric resource samples for the synthetic native Compose CI fixture."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import math
import re
import statistics
import subprocess
import time

SERVICES = ("brewcrm", "brewforecast", "brewforecast-worker", "brew-proxy")
PROBES = ("crm_health", "forecast_beers", "crm_projection_v2")
SAMPLES = 3
MAX_DURATION_MS = 240_000
MAX_BYTES = 16 * 1024 ** 4
ID = re.compile(r"[0-9a-f]{12,64}")
CPU = re.compile(r"([0-9]{1,5}(?:\.[0-9]{1,3})?)%")
MEMORY = re.compile(r"([0-9]{1,12}(?:\.[0-9]{1,4})?)([KMGTPE]i?B|kB|B)")
UNITS = {"B": 1} | {c + "iB": 1024 ** n for n, c in enumerate("KMGTPE", 1)} | {
    c + "B": 1000 ** n for n, c in enumerate("KMGTPE", 1)
} | {"kB": 1000}


def parse_stats(raw):
    """Parse one Docker formatted line; never return unknown or raw fields."""
    if len(raw) > 160:
        return None
    try:
        cpu, memory = raw.decode("ascii").strip().split("\t")
        used = memory.split(" / ", 1)[0]
    except (UnicodeError, ValueError):
        return None
    pc, mem = CPU.fullmatch(cpu), MEMORY.fullmatch(used)
    if not pc or not mem:
        return None
    cpu_pct = float(pc[1])
    memory_bytes = round(float(mem[1]) * UNITS[mem[2]])
    if cpu_pct > 10_000 or memory_bytes > MAX_BYTES:
        return None
    return cpu_pct, memory_bytes


def observe(container, environ):
    if not ID.fullmatch(container):
        return None
    try:
        result = subprocess.run(
            ["docker", "stats", "--no-stream", "--format", "{{.CPUPerc}}\t{{.MemUsage}}", container],
            env=environ, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=8, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_stats(result.stdout) if result.returncode == 0 else None


def duration_ms(begin, end):
    n = (end - begin) * 1000
    return round(n, 3) if math.isfinite(n) and 0 <= n <= MAX_DURATION_MS else None


def summarize_stats(rows):
    result = {"samples": len(rows)}
    if rows:
        cpu, memory = zip(*rows, strict=True)
        result.update(cpu_percent_median=round(statistics.median(cpu), 3),
                      memory_bytes_median=round(statistics.median(memory)),
                      memory_bytes_max=max(memory))
    return result


def summarize_latency(callback, clock=time.monotonic):
    measured = []
    for _ in range(SAMPLES):
        started = clock()
        try:
            ok = callback()
        except (RuntimeError, OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
            ok = False
        value = duration_ms(started, clock())
        if ok is True and value is not None:
            measured.append(value)
    result = {"samples": len(measured)}
    if measured:
        result.update(latency_ms_median=round(statistics.median(measured), 3),
                      latency_ms_max=max(measured))
    return result


def sample(cold_start_ms, containers, probes, environ, *, stats=observe, clock=time.monotonic, wait=time.sleep):
    service_data = {key: [] for key in SERVICES}
    with ThreadPoolExecutor(max_workers=len(SERVICES)) as workers:
        for round_no in range(SAMPLES):
            entries = list(workers.map(lambda key: stats(containers.get(key, ""), environ), SERVICES))
            for key, value in zip(SERVICES, entries, strict=True):
                if value is not None:
                    service_data[key].append(value)
            if round_no + 1 < SAMPLES:
                wait(1)
    summary = {
        "schema": 1,
        "services": {key: summarize_stats(service_data[key]) for key in SERVICES},
        "probes": {key: summarize_latency(probes[key], clock) if key in probes else {"samples": 0}
                   for key in PROBES},
    }
    if cold_start_ms is not None:
        summary["cold_start_ms"] = cold_start_ms
    return summary

MIXED_ROUNDS = 4


def sample_mixed(probes, *, clock=time.monotonic):
    """Fixed read-only mixed request batches; never emit bodies or exceptions."""
    values = {key: [] for key in PROBES}
    completed = 0
    attempted = 0

    def run(key):
        start = clock()
        try:
            ok = probes[key]() is True
        except (RuntimeError, OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
            ok = False
        duration = duration_ms(start, clock())
        return duration if ok else None

    begin = clock()
    with ThreadPoolExecutor(max_workers=len(PROBES)) as pool:
        for _ in range(MIXED_ROUNDS):
            keys = [key for key in PROBES if key in probes]
            attempted += len(keys)
            # All callbacks in the round may execute concurrently. No external
            # endpoint, credential or request shape is configurable here.
            for key, value in zip(keys, pool.map(run, keys), strict=True):
                if value is not None:
                    values[key].append(value)
                    completed += 1
    elapsed = duration_ms(begin, clock())
    report = {"rounds": MIXED_ROUNDS, "max_concurrent_requests": len(PROBES),
              "attempted": attempted, "successful": completed,
              "probes": {key: {"samples": len(rows)} if not rows else {
                  "samples": len(rows),
                  "latency_ms_median": round(statistics.median(rows), 3),
                  "latency_ms_max": max(rows),
              } for key, rows in values.items()}}
    if elapsed is not None and elapsed > 0:
        report["elapsed_ms"] = elapsed
        report["successful_requests_per_second"] = round(completed * 1000 / elapsed, 3)
    return report
