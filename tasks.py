from typing import Optional

from invoke import Context, task

# =============================================================================
# Core Development Tasks
# =============================================================================


@task
def test(c: Context, verbose: bool = False, coverage: bool = True) -> None:
    """Run pytest with coverage.

    Args:
        c: Invoke context.
        verbose: Enable verbose output.
        coverage: Enable coverage reporting.
    """
    verbose_flag = "-v" if verbose else ""
    cov_flag = "--cov=src/nexus --cov-report=term-missing" if coverage else ""
    c.run(f"uv run pytest {verbose_flag} {cov_flag}")


@task
def test_ci(c: Context) -> None:
    """Run tests for CI with XML output.

    Args:
        c: Invoke context.
    """
    c.run(
        "uv run pytest --cov=src/nexus --cov-report=xml --cov-report=term-missing "
        "--junitxml=test-results.xml"
    )


# =============================================================================
# Linting & Formatting
# =============================================================================


@task
def ruff_check(c: Context, fix: bool = False) -> None:
    """Check code with ruff.

    Args:
        c: Invoke context.
        fix: Auto-fix issues.
    """
    print("Checking code with ruff...")
    fix_arg = "--fix --show-fixes" if fix else ""
    c.run(f"uv run ruff check src/ services/ scripts/ tasks.py {fix_arg}")


@task
def ruff_format(c: Context, check_only: bool = False) -> None:
    """Format code with ruff.

    Args:
        c: Invoke context.
        check_only: Only check format without making changes.
    """
    print("Formatting code with ruff...")
    check_arg = "--check" if check_only else ""
    c.run(f"uv run ruff format src/ services/ scripts/ tasks.py {check_arg}")


@task
def mypy(c: Context) -> None:
    """Run mypy type checking.

    Args:
        c: Invoke context.
    """
    print("Type checking with mypy...")
    c.run("uv run mypy src/ tasks.py")


@task
def lint(c: Context) -> None:
    """Run all linting checks (ruff check, ruff format --check, mypy).

    Args:
        c: Invoke context.
    """
    ruff_check(c)
    ruff_format(c, check_only=True)
    mypy(c)


@task
def format(c: Context) -> None:
    """Format and fix all code issues.

    Args:
        c: Invoke context.
    """
    ruff_check(c, fix=True)
    ruff_format(c)


# =============================================================================
# Deployment Tasks
# =============================================================================


@task
def deploy(
    c: Context,
    services: Optional[str] = None,
    preset: Optional[str] = None,
    all_services: bool = False,
    skip_dns: bool = False,
    skip_cloudflared: bool = False,
    dry_run: bool = False,
    yes: bool = False,
) -> None:
    """Deploy Nexus services.

    --services         Comma-separated list of services to deploy
    --preset           Service preset to deploy (core, home)
    --all              Deploy all services
    --skip-dns         Skip OpenTofu DNS management
    --skip-cloudflared Skip starting cloudflared
    --dry-run          Preview changes without applying
    --yes              Skip confirmation prompts

    Examples:
        invoke deploy                           # Deploy 'home' preset (default)
        invoke deploy --preset core             # Deploy core services only
        invoke deploy --services traefik,glance # Deploy specific services
        invoke deploy --all                     # Deploy all available services
    """
    args = []

    if services:
        # Split comma-separated services and pass as positional args
        for svc in services.split(","):
            args.append(svc.strip())
    elif all_services:
        args.append("--all")
    elif preset:
        args.append(f"-p {preset}")
    else:
        # Default to home preset
        args.append("-p home")

    if skip_dns:
        args.append("--skip-dns")
    if skip_cloudflared:
        args.append("--skip-cloudflared")
    if dry_run:
        args.append("--dry-run")
    if yes:
        args.append("-y")

    c.run(f"uv run python -m nexus.cli.deploy {' '.join(args)}")


@task
def restart(
    c: Context,
    services: Optional[str] = None,
    preset: Optional[str] = None,
    all_services: bool = False,
) -> None:
    """Quickly restart/redeploy services.

    If specific services are provided, this securely restarts ONLY those containers
    without wiping other services.
    If no specific services are requested, it redeploys the requested preset
    (default: home) with DNS skipped.
    """
    if services:
        print(f"🔄 Restarting specific services safely: {services}")
        # Run docker compose restart on just the requested services
        c.run(f"docker compose restart {services.replace(',', ' ')}")
    else:
        print("🔄 Performing full safe redeployment of services...")
        deploy(
            c,
            services=None,
            preset=preset or ("home" if not all_services else None),
            all_services=all_services,
            skip_dns=True,
            skip_cloudflared=True,
            yes=True,
        )


@task
def down(c: Context, remove_orphans: bool = True) -> None:
    """Stop containers via docker compose down.

    Runs against the generated docker-compose.yml in the project root.
    Does not re-run OpenTofu or Ansible.
    """
    args = ["docker compose down"]
    if remove_orphans:
        args.append("--remove-orphans")
    c.run(" ".join(args))


@task
def start(c: Context) -> None:
    """Start containers via docker compose up -d.

    Fast start — skips config generation, Ansible, and OpenTofu.
    Runs against the generated docker-compose.yml in the project root.
    """
    c.run("docker compose up -d")


# =============================================================================
# Health & Operations
# =============================================================================


@task
def health(c: Context, domain: Optional[str] = None, verbose: bool = False) -> None:
    """Run health checks.

    Args:
        c: Invoke context.
        domain: Base domain for SSL checks.
        verbose: Enable verbose output.
    """
    args = []
    if domain:
        args.append(f"--domain {domain}")
    if verbose:
        args.append("-v")
    c.run(f"uv run python -m nexus.cli.health {' '.join(args)}")


@task
def ops(
    c: Context,
    daily: bool = False,
    weekly: bool = False,
    monthly: bool = False,
    all_tasks: bool = False,
) -> None:
    """Run operations/maintenance tasks.

    Args:
        c: Invoke context.
        daily: Run daily tasks.
        weekly: Run weekly tasks.
        monthly: Run monthly tasks.
        all_tasks: Run all tasks.
    """
    args = []
    if daily:
        args.append("--daily")
    if weekly:
        args.append("--weekly")
    if monthly:
        args.append("--monthly")
    if all_tasks:
        args.append("--all")
    c.run(f"uv run python -m nexus.cli.operations {' '.join(args)}")


# =============================================================================
# Backup & Restore
# =============================================================================


@task
def backup(c: Context, target: str = "all", dry_run: bool = False) -> None:
    """Back up all service data to restic repositories.

    Args:
        c: Invoke context.
        target: Which repositories to back up ("local", "r2", or "all").
        dry_run: Preview commands without executing.
    """
    args = [f"--target {target}"]
    if dry_run:
        args.append("--dry-run")
    c.run(f"uv run python -m nexus.cli.backup {' '.join(args)}")


@task
def backup_list(c: Context, target: str = "local") -> None:
    """List available backups.

    Args:
        c: Invoke context.
        target: Repository to list snapshots from ("local" or "r2").
    """
    c.run(f"uv run python -m nexus.cli.backup_list --target {target}")


@task
def backup_verify(c: Context) -> None:
    """Verify backup integrity.

    Args:
        c: Invoke context.
    """
    c.run("uv run python -m nexus.cli.backup_verify")


@task
def restore(
    c: Context,
    service: Optional[str] = None,
    snapshot: str = "latest",
    target: str = "local",
    dry_run: bool = False,
    yes: bool = False,
) -> None:
    """Restore service data from backup.

    Use --service to restore specific services; omit for all services.

    Args:
        c: Invoke context.
        service: Service to restore (repeatable via comma-separation not supported;
            run multiple times or use CLI directly for multiple services).
        snapshot: Snapshot ID to restore from (default: latest).
        target: Repository to restore from ("local" or "r2").
        dry_run: Preview restore without executing.
        yes: Skip confirmation prompt.
    """
    args = [f"--snapshot {snapshot}", f"--target {target}"]
    if service:
        args.append(f"--service {service}")
    if dry_run:
        args.append("--dry-run")
    if yes:
        args.append("--yes")
    c.run(f"uv run python -m nexus.cli.restore {' '.join(args)}")


# =============================================================================
# Home Assistant
# =============================================================================


@task
def alarm_pin_sync(c: Context) -> None:
    """Sync the SOPS Alarmo human PIN into Home Assistant.

    Stops HA only when the stored hash differs from the SOPS PIN.

    Args:
        c: Invoke context.
    """
    c.run("uv run python scripts/sync-ha-alarm-pin.py")


# =============================================================================
# Bare Metal Services
# =============================================================================


@task
def install_scrypted(c: Context) -> None:
    """Install Scrypted bare metal on macOS.

    Args:
        c: Invoke context.
    """
    c.run("./scripts/install-scrypted.sh")
