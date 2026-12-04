import asyncio
import inspect
from pathlib import Path

import pytest

# The tests of the async-test hook below run a pytest session of their own.
pytest_plugins = ["pytester"]

TESTS_DIR = Path(__file__).parent
CATEGORIES = {"unit", "integration", "contract"}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # Derive the category marker from the folder, so `pytest -m unit` works
    # without marking each test by hand.
    for item in items:
        category = item.path.relative_to(TESTS_DIR).parts[0]
        if category in CATEGORIES:
            item.add_marker(category)


@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem: pytest.Function) -> bool | None:
    # Runs an `async def` test on a fresh event loop, so no plugin is needed.
    # Fixtures stay synchronous: pytest refuses an async fixture that no
    # plugin handles, so an async test sets up and tears down inside its own
    # coroutine.
    function = pyfuncitem.obj
    if not inspect.iscoroutinefunction(function):
        return None
    # Only the fixtures and parameters pytest resolved: a parameter with a
    # default, or one a `mock.patch` decorator fills, is left to the function.
    arguments = {
        name: pyfuncitem.funcargs[name]
        for name in inspect.signature(function).parameters
        if name in pyfuncitem.funcargs
    }
    asyncio.run(function(**arguments))
    return True


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    # Treat an empty selection as success, matching `passWithNoTests` on the
    # TypeScript side.
    if exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED:
        session.exitstatus = pytest.ExitCode.OK
