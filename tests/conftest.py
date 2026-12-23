"""Import the integration's HA-free modules directly (no Home Assistant needed)."""
import importlib.util
import sys
from pathlib import Path

PKG = Path(__file__).parent.parent / "custom_components" / "formlabs_local"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"formlabs_local_{name}", PKG / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


state = _load("state")
protocol = _load("protocol")
