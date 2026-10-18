"""Measure warm API latency for a fixed medical QA workload."""

from __future__ import annotations

import argparse
import statistics
import time

import httpx


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000/api/ask")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument(
        "--question",
        default="What are the side effects of Metformin?",
    )
    args = parser.parse_args()

    payload = {"question": args.question, "mode": "patient"}
    timings = []
    with httpx.Client(timeout=60) as client:
        for _ in range(max(1, args.repeats)):
            started = time.perf_counter()
            response = client.post(args.url, json=payload)
            response.raise_for_status()
            timings.append(time.perf_counter() - started)

    print(f"samples_seconds={[round(value, 4) for value in timings]}")
    print(f"median_seconds={statistics.median(timings):.4f}")
    print(f"max_seconds={max(timings):.4f}")


if __name__ == "__main__":
    main()
