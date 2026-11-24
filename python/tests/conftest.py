from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).parent
CATEGORIES = {"unit", "integration", "contract"}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # Derive the category marker from the folder, so `pytest -m unit` works
    # without marking each test by hand.
    for item in items:
        category = item.path.relative_to(TESTS_DIR).parts[0]
        if category in CATEGORIES:
            item.add_marker(category)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    # Treat an empty selection as success, matching `passWithNoTests` on the
    # TypeScript side.
    if exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED:
        session.exitstatus = pytest.ExitCode.OK
