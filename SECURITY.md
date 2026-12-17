# Security Policy

## Local-First Architecture & Secrets Handling
- All API keys and tokens are stored solely in `.secrets.json` with `0600` file permissions and excluded from Git via `.gitignore`.
- `comms_api_server.py` and `notify_hub` bind exclusively to `127.0.0.1` (loopback only). Do not expose these ports directly to untrusted networks.
- Logs and error responses are sanitized against known secret values before persisting.
- Before committing or opening a pull request, ensure `.secrets.json`, `relay_config.json`, `data/*.db`, `logs/`, `output/`, and `sessions/` are never staged.

## Reporting a Vulnerability
Please report security issues privately via GitHub Security Advisories (do not include live API keys, personal endpoints, or tokens in public issues).
