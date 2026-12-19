import os as _os
import sys as _sys

_MIN_PYTHON = (3, 12)


def _check_python_version(version_info=None):
    info = _sys.version_info if version_info is None else version_info
    if tuple(info[:2]) < _MIN_PYTHON:
        found = ".".join(str(x) for x in info[:3])
        raise RuntimeError(
            "robocoder requires Python 3.12 or newer (found {}). "
            "Create a Python 3.12+ venv, e.g. `python3.12 -m venv .venv`.".format(found)
        )


def _default_mujoco_gl(platform=None):
    plat = _sys.platform if platform is None else platform
    if plat.startswith("linux"):
        return "egl"
    if plat == "darwin":
        return "cgl"
    return None


def _configure_mujoco_gl(env=None, platform=None):
    target = _os.environ if env is None else env
    existing = target.get("MUJOCO_GL", "")
    if existing.strip():
        return existing
    default = _default_mujoco_gl(platform)
    if default is not None:
        target["MUJOCO_GL"] = default
    return default


_check_python_version()
_configure_mujoco_gl()

__version__ = "0.1.0"
__all__ = ["__version__"]
