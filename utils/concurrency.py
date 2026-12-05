"""Adaptive concurrency limits tuned for mixed CPU/GPU workloads (LLM + Forge + UI)."""

import os


def get_io_workers() -> int:
    """Return bounded worker count for lightweight I/O and image preparation pools."""
    cpu = os.cpu_count() or 4
    return max(2, min(6, cpu // 2))


def get_embed_threads() -> int:
    """Return bounded CPU thread count for FastEmbed / ONNX Runtime."""
    cpu = os.cpu_count() or 4
    return max(1, min(4, cpu // 2))


def get_anyio_thread_limit() -> int:
    """Return bounded AnyIO default thread limiter tokens for the mobile gateway."""
    cpu = os.cpu_count() or 4
    return max(4, min(8, cpu))
