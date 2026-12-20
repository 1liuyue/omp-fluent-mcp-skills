# Security Policy

- **No Secrets in Repository**: Never commit API keys, `.omp/config.yml`, `ANSYSLMD_LICENSE_FILE` endpoints, or Fluent `server-info.*` files.
- **Out-of-Band Authorization**: Activating `Permission Grant` and issuing `Physical PASS` strictly require out-of-band CLI confirmation and cannot be performed by MCP tools.
- **Path & Subprocess Confinement**: All external inputs pass `resolve_confined_path` (blocking UNC, ADS, symlinks, and Windows junctions); batch workers run with `shell=False`, sanitized minimal env (`NO_PROXY=*`), and Windows Job Object tree termination.
- **Reporting**: Open a private security advisory or redact host paths/credentials before filing an issue.
