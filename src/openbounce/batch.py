"""Verify many addresses at once without hammering any one mail server.

Addresses are grouped by domain. Each domain is checked by at most
`per_domain` workers with a delay between checks, while different domains run
in parallel. Ctrl-C stops promptly: queued work is cancelled and in-flight
checks finish within their session deadline.
"""

from __future__ import annotations

import queue
import threading
import time
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Iterable, Iterator, Optional

from .verifier import VerificationResult, Verifier

DEFAULT_WORKERS = 8
DEFAULT_DOMAIN_DELAY = 0.5
DEFAULT_PER_DOMAIN = 2  # parallel connections to one big domain (Gmail-heavy lists)


def verify_many(
    emails: Iterable[str],
    verifier: Optional[Verifier] = None,
    workers: int = DEFAULT_WORKERS,
    domain_delay: float = DEFAULT_DOMAIN_DELAY,
    on_result: Optional[Callable[[VerificationResult], None]] = None,
    per_domain: int = DEFAULT_PER_DOMAIN,
) -> list[VerificationResult]:
    """Verify addresses and return results in input order (duplicates checked once)."""
    verifier = verifier or Verifier()
    unique: "OrderedDict[str, str]" = OrderedDict()
    for e in emails:
        key = str(e).strip().lower()
        if key and key not in unique:
            unique[key] = str(e).strip()

    results: dict[str, VerificationResult] = {}
    for key, res in _run(unique, verifier, workers, domain_delay, per_domain):
        results[key] = res
        if on_result:
            on_result(res)

    return [results[k] for k in unique if k in results]


def _run(unique, verifier, workers, domain_delay, per_domain=1) -> Iterator[tuple[str, VerificationResult]]:
    by_domain: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for key, original in unique.items():
        domain = key.rsplit("@", 1)[-1] if "@" in key else ""
        by_domain[domain].append((key, original))

    done: "queue.Queue[tuple[str, VerificationResult] | None]" = queue.Queue()
    stop = threading.Event()

    def work(items: list[tuple[str, str]]) -> None:
        try:
            talked = False
            for key, original in items:
                if stop.is_set():
                    return
                if talked and domain_delay:
                    # Only pause after we actually talked to the mail server.
                    if stop.wait(domain_delay):
                        return
                res = verifier.verify(original)
                talked = res.smtp_code is not None or res.reason in ("timeout", "connection_refused")
                done.put((key, res))
        finally:
            done.put(None)

    # Split each domain into at most `per_domain` lanes, biggest first so one
    # huge domain doesn't become the long tail.
    jobs = []
    for items in by_domain.values():
        lanes = max(1, min(per_domain, len(items) // 20 or 1))
        jobs.extend(items[i::lanes] for i in range(lanes))
    jobs.sort(key=len, reverse=True)

    pool = ThreadPoolExecutor(max_workers=max(1, workers))
    try:
        for items in jobs:
            pool.submit(work, items)
        finished = 0
        while finished < len(jobs):
            try:
                item = done.get(timeout=0.5)  # short waits keep Ctrl-C responsive
            except queue.Empty:
                continue
            if item is None:
                finished += 1
            else:
                yield item
    finally:
        stop.set()
        pool.shutdown(wait=False, cancel_futures=True)
