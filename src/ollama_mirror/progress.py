"""Progress callback types shared across layers."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeAlias

from .models import ProgressEvent

ProgressCallback: TypeAlias = Callable[[ProgressEvent], None]


def emit(callback: ProgressCallback | None, event: ProgressEvent) -> None:
    if callback is not None:
        callback(event)
