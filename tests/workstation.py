"""Isolate the OS account directory, never the fence, locks, capacity or Run ledgers."""
from pathlib import Path
from unittest.mock import patch


def isolated_workstation(root):
    from omp_platform.store import _coordination

    home = Path(root).resolve(strict=True)

    def locations():
        visible = (path for path in _coordination._legacy_locations(home) if path.is_relative_to(home))
        return home, (home / 'Temp', home, *visible)

    return patch.object(_coordination, '_account_paths', new=locations)
