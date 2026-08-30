import argparse
import concurrent.futures
import json
import math
import time
import urllib.request


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Benchmark the demo answer SSE endpoint")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--question", required=True)
    parser.add_argument("--requests", type=int, default=20)
    parser.add_argument("--concurrency", type=int, default=5)
    parser.add_argument("--p95-target-seconds", type=float, default=10.0)
    return parser.parse_args()


def _single(url: str, question: str) -> tuple[float, int]:
    body = json.dumps({"question": question}).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    started = time.perf_counter()
    with urllib.request.urlopen(request, timeout=120) as response:
        response.read()
        status = response.status
    return time.perf_counter() - started, status


def main() -> None:
    arguments = _arguments()
    if arguments.requests <= 0 or arguments.concurrency <= 0:
        raise SystemExit("requests and concurrency must be positive")
    url = (
        f"{arguments.base_url.rstrip('/')}/api/v1/demo/sessions/"
        f"{arguments.session_id}/messages"
    )
    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=arguments.concurrency
    ) as executor:
        results = list(
            executor.map(
                lambda _: _single(url, arguments.question),
                range(arguments.requests),
            )
        )
    wall_seconds = time.perf_counter() - started
    durations = sorted(duration for duration, _ in results)
    p95 = durations[max(math.ceil(len(durations) * 0.95) - 1, 0)]
    errors = sum(status < 200 or status >= 300 for _, status in results)
    report = {
        "requests": arguments.requests,
        "concurrency": arguments.concurrency,
        "wall_seconds": wall_seconds,
        "throughput_qps": arguments.requests / wall_seconds,
        "latency_seconds": {
            "min": durations[0],
            "average": sum(durations) / len(durations),
            "p95": p95,
            "max": durations[-1],
        },
        "http_error_count": errors,
        "p95_target_seconds": arguments.p95_target_seconds,
        "passed": errors == 0 and p95 <= arguments.p95_target_seconds,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
