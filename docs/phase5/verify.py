"""Recalculate the release checks from saved synthetic measurements. No network or database."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def read(name):
    return json.loads((ROOT / name).read_text(encoding="utf8"))


def verify():
    summary = read("verification.json")
    for name, digest in summary["sha256"].items():
        if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"File differs from recorded evidence: {name}")
    failures = []
    for mode in ("accelerated", "accelerated-repeat", "timed"):
        report = read(mode + ".json")
        counts = report["integrity"]
        assert report["settings"]["timed"] == (mode == "timed")
        assert report["collision"] == [201] + [409] * 7
        assert counts["confirmed"] == counts["delivered"] == counts["occupied"] == 331
        assert counts["worklist_unique"] == counts["worklist_rows"] == 481
        assert counts["closed_visit_count"] == 150
        assert all(counts[k] == 0 for k in (
            "lost_or_extra", "duplicate_actions", "duplicate_active_slots", "delivery_mismatch"
        ))
        for label, minutes, requests in (("peak", 60, 552), ("double", 15, 273), ("shift", 480, 2256)):
            profile = report["profiles"][label]
            assert profile["requests"] == requests and not profile["errors"]
            assert profile["samples"][-1]["pending"] == 0
            assert profile["samples"][-1]["minute"] == minutes - 1
            if mode == "timed":
                assert profile["elapsed_seconds"] >= minutes * 60 - 0.1
            metrics = profile["timings_ms"]
            assert metrics["booking_commit"]["n"] == metrics["booking"]["n"]
            for name in ("overview", "history", "appointments", "staff_search", "export", "booking_commit"):
                limit = 1000 if name == "booking_commit" else 500
                value = metrics[name]["p95"]
                if value >= limit:
                    failures.append(f"{mode} {label} {name} p95 {value} ms (target <{limit})")
        print(f"PASS {mode} volume, collision, reconciliation and ending queues")
    scale = read("staff.json")
    assert scale["warm_connections"] == 10
    comparison = read("pool-comparison.json")
    assert [row["warm_connections"] for row in comparison] == [4, 4, 8, 8, 10, 10]
    for row in comparison:
        assert row["requests"] == 844 and not row["errors"] and row["unique_rows"] == scale["unique_rows"]
        if row["warm_connections"] == 10:
            for key in ("admin_8", "admin_16", "shared_network"):
                if row["timings_ms"][key]["p95"] >= 500:
                    failures.append(f"{key} repeat at ten warm connections reached 500 ms")
    assert scale["requests"] == 844 and not scale["errors"] and scale["worker_drain_heartbeat"]
    assert scale["unique_rows"] == {"directory": 10000, "services": 10000, "visits": 10000}
    assert scale["max_page_size"] == 50
    for name, metrics in scale["timings_ms"].items():
        if metrics["p95"] >= 500:
            failures.append(f"staff {name} p95 {metrics['p95']} ms (comparison <500)")
    print("PASS shared network, bounded staff pages and heartbeat")
    layouts = read("layouts.json")
    assert len(layouts) == len({(r["width"], r["path"]) for r in layouts}) == 27
    assert all(r["status"] == 200 and r["main"] == 1 and not r["overflow"]
               and not r["errors"] and not r["buttonsWithoutName"] and 0 < r["bytes"] <= 700000
               for r in layouts)
    print("PASS 27 layout samples and script budget")
    if failures:
        raise SystemExit("Latency targets missed\n" + "\n".join(failures))
    print("PASS recorded p95 comparisons. This is a local synthetic exercise only.")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O so verification assertions are enabled")
    verify()
