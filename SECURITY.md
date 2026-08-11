# Security Policy

## Reporting a vulnerability

Please do not open a public issue for security vulnerabilities. Instead,
report them privately via [GitHub Security
Advisories](https://github.com/rroemhild/httpclient-mqtt-bridge/security/advisories/new)
for this repository.

Include, if possible:
- a description of the vulnerability and its potential impact
- steps to reproduce
- affected version/commit

## Scope

This project handles credentials (a system-wide API key, MQTT broker
credentials, optionally per-route broker credentials). Relevant areas for
security review include:
- authentication/authorization in `app/main.py` (`require_api_key`)
- how `config.json` / `routes.json` secrets are loaded and whether they
  could leak via logs, error messages, or the `/endpoints` response
- MQTT connection handling in `app/mqtt_client.py`, including TLS usage

## Supported versions

This project does not yet follow a formal versioning/support policy.
Security fixes are applied to the `main` branch.
