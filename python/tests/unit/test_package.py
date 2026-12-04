import ast
import tomllib
from importlib.util import resolve_name
from pathlib import Path

PYTHON_DIR = Path(__file__).resolve().parents[2]
PACKAGE_DIR = PYTHON_DIR / "src" / "chat_kit"


def _excluded() -> set[Path]:
    config = tomllib.loads((PYTHON_DIR / "pyproject.toml").read_text("utf-8"))
    patterns = config["tool"]["hatch"]["build"]["targets"]["wheel"]["exclude"]
    return {PYTHON_DIR / pattern for pattern in patterns}


def _module_path(name: str) -> Path:
    return PYTHON_DIR / "src" / Path(*name.split(".")).with_suffix(".py")


def _imported(path: Path, node: ast.Import | ast.ImportFrom) -> list[str]:
    # Every module an import statement may load, relative forms resolved
    # against the importing module's package.
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    # A module and a package's __init__ both live in their folder's package.
    package = ".".join(path.relative_to(PYTHON_DIR / "src").parent.parts)
    base = resolve_name("." * node.level + (node.module or ""), package)
    return [base] + [f"{base}.{alias.name}" for alias in node.names]


def test_the_wheel_leaves_out_the_fixture_writers() -> None:
    contract = PACKAGE_DIR / "contract"

    assert {
        contract / "export.py",
        contract / "fixtures.py",
        contract / "http_fixtures.py",
        contract / "reader_fixtures.py",
        contract / "stream_fixtures.py",
    } <= _excluded()


def test_no_shipped_module_imports_one_the_wheel_leaves_out() -> None:
    # An installed package that imported a left-out module would fail on
    # import, though every test in this checkout passes.
    excluded = _excluded()
    shipped = [path for path in PACKAGE_DIR.rglob("*.py") if path not in excluded]

    for path in shipped:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import | ast.ImportFrom):
                names = _imported(path, node)
                assert not {_module_path(name) for name in names} & excluded, path
