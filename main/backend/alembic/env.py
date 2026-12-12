"""Alembic environment — wired to the application's metadata and DATABASE_URL.

Baseline revision is generated during the integration phase, once every module's models have stabilised:
    alembic revision --autogenerate -m "baseline"
In Docker: `alembic upgrade head` runs before the API starts (AUTO_CREATE_SCHEMA=false).
"""
from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from app.core.config import get_settings
from app.core.modules import import_models
from app.models import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

import_models()  # module-owned tables
target_metadata = Base.metadata
URL = get_settings().database_url


def run_migrations_offline() -> None:
    context.configure(url=URL, target_metadata=target_metadata, literal_binds=True, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(URL, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
