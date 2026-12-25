"""Names shared by the tests that need a running Resolve."""

import os

import pytest

SCRATCH = "ROUGHCUT_TEST_SCRATCH"
PLACEHOLDER = "ROUGHCUT_TEST_PLACEHOLDER"  # Resolve closes a project only when it can open another
live = pytest.mark.skipif(os.environ.get("ROUGHCUT_RESOLVE_TESTS") != "1", reason="set ROUGHCUT_RESOLVE_TESTS=1")
