"""Run the observer (``entry.cli``).

Started by the kernel as ``python -I -S <this file>``: no site-packages and
no ``backend`` package, so this folder is loaded as a package of its own
(``sovereign_observer``) and nothing outside the standard library is
imported. Started as ``python -m backend.core.sovereign_observer`` it is the
ordinary package."""
import sys

if __package__:
    from .entry import cli
else:
    import importlib.util
    import os

    _HERE = os.path.dirname(os.path.realpath(__file__))
    _SPEC = importlib.util.spec_from_file_location(
        "sovereign_observer", os.path.join(_HERE, "__init__.py"), submodule_search_locations=[_HERE])
    _PACKAGE = importlib.util.module_from_spec(_SPEC)
    sys.modules["sovereign_observer"] = _PACKAGE
    _SPEC.loader.exec_module(_PACKAGE)
    from sovereign_observer.entry import cli

raise SystemExit(cli(sys.argv[1:]))
