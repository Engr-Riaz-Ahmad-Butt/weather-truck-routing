"""Shared fixtures.

The cache is cleared around every test because caching is deliberately
load-bearing in this app: without this, a cached route from one test would
silently satisfy the next and hide real failures.
"""

from __future__ import annotations

import pytest
from django.core.cache import cache


@pytest.fixture(autouse=True)
def clear_cache():
    cache.clear()
    yield
    cache.clear()
