"""Keep the bundled text-workflow dependencies local to the R52 installation."""
from pathlib import Path
import os
import sys


def activate():
    private_site = Path(__file__).resolve().parents[1] / "text-flow-deps"
    if not (private_site / "langgraph" / "graph" / "__init__.py").is_file():
        from importlib.util import find_spec
        try:
            return all(find_spec(name) is not None for name in (
                "langgraph.graph", "langgraph.checkpoint.sqlite", "litellm", "pydantic_ai"))
        except ModuleNotFoundError:
            return False
    path = str(private_site)
    if os.name == "nt" and not path.startswith("\\\\?\\"):
        path = "\\\\?\\" + path
    if path not in sys.path:
        sys.path.append(path)
    return True
