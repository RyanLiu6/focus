# Nexus Repository Guidelines

This file is the single source of truth for contributors and coding agents.
`AGENTS.md` is a symlink to it.

## What This Repo Is

Nexus is a self-hosted homelab stack:

- **Services:** one directory per service under `services/<name>/`, each with a
  `service.yml` manifest and one or more `docker-compose.yml` fragments.
- **Deployment:** `infra.py` (PyInfra) merges the selected fragments into a
  generated root `docker-compose.yml`, writes `.env`, applies launchd/cron
  jobs, and runs `docker compose up -d`.
- **Python:** installable package under `src/nexus/` (config, service
  discovery, deploy, health, backup/restore, maintenance CLIs).
- **Edge:** Traefik + Cloudflare (ACME DNS-01, DDNS, tunnel), Pocket ID for
  OIDC, Tinyauth for Traefik ForwardAuth.
- **Secrets:** SOPS with age (`config/secrets.enc.yml`).
- **Infra:** OpenTofu/Terraform in `terraform/`; Invoke tasks in `tasks.py`.
- **Docs:** user-facing guides in `docs/`, service notes in
  `services/<name>/README.md`.

Target platform is macOS (Docker Desktop/OrbStack) with Linux support where
scripts allow it.

## Environment and Commands

Use `uv` for everything; it reads `pyproject.toml` and the committed
`uv.lock`. Never install with `pip` or invoke a bare `python`/`pytest`.

```bash
./scripts/bootstrap          # installs uv/deps/hooks, creates data dirs
uv sync --all-extras         # sync the locked environment
uv run pre-commit install    # once per checkout
```

Development checks (run these before handing work back):

```bash
uv run invoke lint           # ruff check + ruff format --check + mypy
uv run invoke test           # pytest with coverage
uv run invoke format         # auto-fix formatting
```

Direct equivalents, matching CI:

```bash
uv run ruff check src/ services/ scripts/ tasks.py
uv run ruff format --check src/ services/ scripts/ tasks.py
uv run mypy src/ tasks.py
uv run pytest --cov=src/nexus --cov-report=term-missing
```

CI runs on every PR to `main`:

- `lint`: ruff + mypy on `src/` (and ruff on `scripts/`).
- `test`: pytest with `--cov-fail-under=90`; the gate is real.
- `secrets`: gitleaks over full history.
- `docs-stale-terms`: fails if `docs/`, `README.md`, or `services/` mention
  removed services (`authentik`, `grafana`, `ansible`).
- `docker-compose-validate`: `docker compose config` for every service file.
- `opentofu-validate`: `tofu -chdir=terraform init -backend=false` and
  `validate`.

Deployment is destructive. Run these only when the user explicitly asks:

```bash
uv run invoke deploy --preset home
uv run invoke restart --services traefik
uv run invoke down
```

## Source Layout

| Path | Purpose |
|------|---------|
| `infra.py` | PyInfra playbook; generates config and deploys. Import has side effects. |
| `tasks.py` | Invoke entry points; thin wrappers around `uv run`. |
| `src/nexus/config.py` | Paths, presets, private-overlay discovery. |
| `src/nexus/services.py` | `service.yml` manifests, service discovery, dependency resolution. |
| `src/nexus/cli/` | Click CLIs (`nexus-deploy`, `nexus-health`, etc.). |
| `src/nexus/deploy/` | Docker and Terraform/OpenTofu helpers. |
| `src/nexus/health/` | Health checks, including Docker/SSL/permissions. |
| `src/nexus/restore/`, `operations/` | Restic restore and maintenance routines. |
| `services/<name>/` | Compose fragment, manifest, README, service assets. |
| `templates/` | Jinja templates rendered by `infra.py`. |
| `terraform/` | Cloudflare DNS/tunnel/R2 resources. |

Tests live either next to the code (`src/nexus/<module>/tests/`) or in
`src/nexus/tests/` as cross-service contract tests.

## Python Conventions

- Python 3.12+, fully type-annotated public functions.
- Ruff: 88-column lines, double quotes, LF, Google docstring convention.
  `Optional[X]` and `Union[A, B]` are intentional (UP007/UP045 are disabled).
- Mypy: `disallow_incomplete_defs`, `check_untyped_defs`,
  `warn_unreachable`, `strict_equality`. Tests and `conftest.py` are excluded.
- Use `pathlib.Path`, dataclasses for structured records, f-strings, and
  context managers. No mutable default arguments.
- Prefer `nexus.utils.run_command` or
  `subprocess.run([...], check=True, capture_output=True, text=True)`.
  Never `shell=True`; never log or echo secret values.
- Raise specific exceptions with actionable messages. Do not silently fall
  back to insecure behavior (notably: never reintroduce plaintext secret
  loading).
- Use module-level `logging` for library code; `print` only for CLI output.
- Avoid import-time side effects except in `infra.py`, which is a playbook.
- Keep tests deterministic and offline. Mock `subprocess`/HTTP; never sleep
  to wait for a service.

## Service and Compose Conventions

Every service must have:

1. `services/<name>/service.yml`:
   ```yaml
   name: service-name
   description: One-line purpose.
   subdomain: subdomain            # or subdomains: [a, b]
   public: false                   # true only for DNS-01/DDNS exposure
   dependencies: [traefik]
   ```
2. `services/<name>/docker-compose.yml` with:
   - `restart: unless-stopped`
   - `deploy.resources.limits.memory` (and a sensible reservation)
   - `healthcheck` for databases/queues
   - image references use readable release tags (`repo:tag`), not digest pins
3. A `README.md` covering purpose, architecture, secrets, and operations.

Contract tests enforce memory limits, restart policy, HTTPS labels, and
database healthchecks. If you add a service, add it to a preset in
`config/presets.yml` and run the compose validation.

### Generated Files (Never Hand-Edit)

These are produced by `infra.py` or deployment and are gitignored:

- `docker-compose.yml` (root; merged from fragments)
- `.env`
- `services/glance/glance.generated.yml`
- `services/headscale/headplane.yaml`
- `tailscale/access-rules.yml`, `tailscale/acl.hujson`
- Terraform state and plans

Change the fragment or template that generates them instead.

### Networking and Traefik

- Network isolation is intentional. Sensitive apps join a dedicated bridge
  (for example `nexus_auth`, `nexus_backrest`, `nexus_glance`,
  `nexus_teslamate`, `nexus_transmission`); only Traefik joins all of them.
- `traefik.docker.network=<network>` must match the container's actual
  network or routing breaks.
- All HTTPS routers use either `internal-chain@file` (app handles its own
  auth/OIDC) or `tinyauth-chain@file` (ForwardAuth via Pocket ID). Tests
  reject HTTPS routers with neither.
- Static IPs are cross-file contracts:
  - `192.168.156.8` — Traefik on `nexus_auth`, also
    `TINYAUTH_AUTH_TRUSTEDPROXIES`.
  - `192.168.158.8` — Traefik on `nexus_transmission`, also Transmission's
    RPC whitelist.
  `192.168.117.8` is Traefik's fixed address on `nexus`. Changing any of
  these requires updating every consumer, test, and doc together.
- Keep the Docker socket out of application containers. Docker access goes
  through the read-only `socket-proxy`; it publishes only on loopback
  (`127.0.0.1:2375`) for the host-networked `beszel-agent`.
- Publish only edge ports (80/443, Headscale UDP) plus the loopback-only
  socket proxy. Everything else is routed by Traefik or reachable only inside
  its bridge.

### Configuration and Secrets

- Secrets live only in `config/secrets.enc.yml` (SOPS + age). `infra.py`
  requires `sops` and refuses plaintext; `read_vault()` deliberately supports
  an unencrypted file only for local development.
- Never commit `.env`, decrypted YAML, keys, Terraform state, restic
  passwords, or generated credentials. Pre-commit gitleaks and CI enforce
  this.
- Generated files containing secrets are written with mode `0600`
  (`os.umask(0o077)` in `infra.py`). Keep it that way.
- When adding a secret, add a `CHANGE_ME` entry plus generation guidance to
  `config/secrets.sample.yml`, consume it via `${VAR}` in compose, and make
  `infra.py` fail clearly if a required value is missing.
- Access policies are deny-by-default. Do not weaken Tinyauth ACLs, Tailscale
  IP allowlists, RPC whitelists, read-only mounts, `no-new-privileges`, or
  network isolation to make a local test pass.

### Scripts

- Bash scripts use `set -euo pipefail`, quote expansions, and clean up
  temporary files and locks they own. Locks must be released only by the
  process that acquired them.
- Never pass secrets as command-line arguments (visible in `ps`); pass them
  through the environment or files with restrictive permissions.
- `scripts/bootstrap` verifies upstream installer checksums; update hashes
  deliberately after reviewing an upstream change.

### Terraform / OpenTofu

```bash
tofu -chdir=terraform init -backend=false
tofu -chdir=terraform validate
```

Credentials come from the SOPS vault via `TF_VAR_*`. Never run `apply` or
`destroy` without explicit user approval, and never commit state.

## Documentation

- Public docs must not contain private topology, personal hostnames, LAN
  addresses, alarm schedules, or credentials. Move operational detail to the
  private overlay/workspace.
- Keep `README.md` quick-start instructions runnable; if a task is removed,
  update every reference.
- Service behavior changes require a matching `services/<name>/README.md`
  update. Security-relevant changes also belong in `docs/ACCESS_CONTROL.md`
  or `docs/DEPLOYMENT.md`.
- Do not reference removed services (`authentik`, `grafana`, `ansible`), even
  in comments and templates.

## Git and Pull Requests

- Conventional Commits with a scope when useful:
  `fix(security): ...`, `feat(auth): ...`, `docs: ...`, `chore: ...`.
- Keep commits focused; do not mix security remediation with refactors.
- Branch names use a category prefix: `security/<topic>`, `renovate/<dep>`,
  `feat/<topic>`.
- Run `uv run invoke lint` and `uv run invoke test` before pushing. If the
  change is Compose-only, also validate with `docker compose config` and run
  the affected contract tests.
- Update tests when behavior or contracts change; do not pin generated text
  or deleted service names.

## Generic Python Practices

- Prefer standard library and existing dependencies over new packages. Adding
  a runtime dependency requires a concrete need and a lockfile update.
- Design for testability: keep I/O at the edges, accept paths/commands as
  parameters, and avoid hidden global state.
- Use `dataclasses` and small typed helpers instead of untyped dicts crossing
  module boundaries.
- Catch narrow exceptions; add context when re-raising. Never swallow errors
  that operators need to see.
- Validate external input (YAML, JSON, env, subprocess output) at the
  boundary and fail with an actionable message.
- Keep functions short and side effects explicit; prefer pure helpers for
  parsing/merging logic.
- Document non-obvious invariants and security assumptions in comments, not
  narration of the code.

## Definition of Done

1. The change follows existing patterns and updates the source fragment or
   template, not generated artifacts.
2. Tests and contract tests cover behavior changes; no secrets or private
   topology enter the repo.
3. `uv run invoke lint` passes.
4. `uv run invoke test` passes (and coverage stays >= 90%).
5. Compose/Terraform changes validate locally, and affected service docs are
   updated.
6. The final report names the checks that ran and any residual risk.
