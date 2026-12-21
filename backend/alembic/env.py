import sys
from pathlib import Path
from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool

from alembic import context
from alembic.script import ScriptDirectory

# Allow importing backend modules
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from backend.database import Base
from backend.models import Dataset, Image, Video, BackgroundJob, ThresholdSettings, DatasetBranch, DatasetVersion, VersionImageState, ComfyPlan, ComfyRow  # noqa: F401 - needed for autogenerate

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def get_url() -> str:
    from backend.config import settings
    # Alembic needs a sync URL (no +aiosqlite)
    return str(settings.database_url).replace("+aiosqlite", "")


def run_migrations_offline() -> None:
    url = get_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _alembic_cmd_name() -> str | None:
    opts = getattr(config, "cmd_opts", None)
    cmd = getattr(opts, "cmd", None)
    if isinstance(cmd, tuple) and cmd and callable(cmd[0]):
        return cmd[0].__name__
    return None


def run_migrations_online() -> None:
    url = get_url()
    from backend.services.db_maintenance import (
        backup_before_migration_sync,
        clear_migration_sentinel_sync,
    )

    heads = ScriptDirectory.from_config(config).get_heads()
    backup_path = backup_before_migration_sync(url, heads, cmd_name=_alembic_cmd_name())
    if backup_path is not None:
        print(f"Pre-migration database backup ready: {backup_path}")

    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = url
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
    clear_migration_sentinel_sync(url)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
