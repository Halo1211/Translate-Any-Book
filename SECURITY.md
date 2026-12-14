# Security

## Design summary

TAB is designed to run on the user's computer. Its web dashboard binds to `127.0.0.1` and uses a per-process token for state-changing actions. Paths used for workspace and output are checked for containment, and writes are made atomically where supported. HTTP redirects are refused; loopback requests bypass configured proxies. OCR and the Ollama default endpoint use loopback. CLI workers receive an environment-variable allowlist, with explicitly configured pass-through variables. API secrets are read from environment variables named in settings; TAB rejects secret values in settings. Telemetry is disabled by default.

These controls reduce risk but do not make untrusted files, third-party providers, or the user's computer risk-free. A cloud provider receives book text when selected and authorized. Check its own data handling terms.

## Report a vulnerability

Open a **private GitHub security advisory** for the repository. Include steps to reproduce and the affected version. Avoid posting exploit details or private book contents in a public issue.

## Out of scope

- Provider account security, model behavior, billing, retention, or training practices.
- Malware or vulnerabilities in the operating system, Python, installed CLI tools, model servers, or dependencies.
- A user's deliberate choice to send a book to a cloud provider.
- Protection against an attacker who already controls the user's account or computer.
- Features marked pending or absent in `docs/FEATURE_PARITY_MATRIX.md`.
