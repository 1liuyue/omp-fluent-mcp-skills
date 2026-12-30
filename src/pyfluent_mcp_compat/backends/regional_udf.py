"""Restart only an owned Fluent solver."""
def restart_solver(backend, plan, guard):
    """Replace only the owned solver, preserving transaction checkpoints and source provenance."""
    old = backend._require_session()
    guard()
    result = backend.close_session(wait=30)
    if result['exited'] is not True or result['wait_confirmed'] is not True:
        raise ValueError('solver_exit_unverified')
    guard()
    backend.connect()
    guard()
    session = backend._require_session()
    matrix = guard.host
    if (session is old or session.get_fluent_version().value != matrix['product_version']
            or str(session.application_runtime.get_build_info().build_id) != matrix['build_id']
            or session.health_check.is_serving is not True):
        raise ValueError('solver_restart_host_mismatch')
    guard()
    return session
