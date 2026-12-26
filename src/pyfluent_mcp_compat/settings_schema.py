"""Inspect generated solver classes, never a session or caller-provided attribute."""
from __future__ import annotations

from itertools import islice


def _children(node):
    template = getattr(node, 'child_object_type', None)
    if template is not None:
        yield '*', template
    classes = getattr(node, '_child_classes', {})
    for key in getattr(node, 'child_names', ()):
        yield key, classes[key]


def _matches(node, path, term):
    for key, child in _children(node):
        full = f'{path}.{key}'
        if term in key.lower():
            yield full
        yield from _matches(child, full, term)


def _resolve(root, path):
    node = root
    for part in path.split('.')[1:]:
        if part in getattr(node, 'command_names', ()):
            node = node._child_classes[part]
        else:
            node = next((child for key, child in _children(node) if key == part), None)
        if node is None:
            break
    return node


def discover_settings(path: str, query: str) -> dict:
    info = dict(source='generated_solver_settings', version='242', runtime_verified=False)
    try:
        from ansys.fluent.core.generated.v242.solver.settings import root
    except ImportError:
        return dict(info, status='unavailable', reason='v242_settings_unavailable')
    node = _resolve(root, path)
    if node is None:
        return dict(info, status='error', error_code='unknown_setting', path=path)
    if query:
        matches = list(islice(_matches(node, path, query.lower()), 51))
        return dict(info, status='ok', path=path, matches=matches[:50], truncated=len(matches) > 50)
    return dict(info, status='ok', path=path, description=(node.__doc__ or '').strip(),
                children=[key for key, _ in _children(node)], commands=list(getattr(node, 'command_names', ())),
                arguments=list(getattr(node, 'argument_names', ())))
