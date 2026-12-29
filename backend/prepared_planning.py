"""One-use handoff of a budgeted planning request within a scheduler tick."""
from contextlib import contextmanager
from contextvars import ContextVar

from .native import digest


_prepared = ContextVar('prepared_planning', default=None)


def stamp(engine, project):
    frozen = (project.get('planning_staging') or {}).get('frozen') or {}
    profile = engine.provider.profile()
    interface = tuple(profile.get(field) for field in ('mode', 'profile_id', 'configuration_sha256', 'config_revision'))
    return (project['id'], project['version'], project['draft'].get('confirmed_version'),
            frozen.get('catalog_sha256'), digest(frozen.get('catalog', project['assets'])),
            interface, dict(engine._input_capacity()))


@contextmanager
def offer(engine, project, kind, episode_ids, scoped, sources, request, state):
    entry = (engine, project, state, kind, tuple(episode_ids), scoped, sources, request)
    token = _prepared.set(entry)
    try:
        yield
    finally:
        _prepared.reset(token)


def take(engine, project, kind, episode_ids, scoped):
    entry = _prepared.get()
    if entry is None:
        return None
    owner, snapshot, state, task, scope, scope_only, sources, request = entry
    if (owner is engine and snapshot is project and task == kind
            and scope == tuple(episode_ids or ()) and scope_only == scoped
            and state == stamp(engine, project)):
        _prepared.set(None)
        return sources, request
    return None
