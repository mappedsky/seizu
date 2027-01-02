import importlib

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from reporting.services.report_store.sql import ChatStepThinkingRecord

migration = importlib.import_module("reporting.migrations.versions.0026_chat_step_thinking")


async def test_the_migration_creates_the_table_the_store_uses():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()  # guarded, so a second pass adds nothing
        inspector = sa.inspect(connection)
        columns = {column["name"] for column in inspector.get_columns("chat_step_thinking")}
        indexes = {index["name"] for index in inspector.get_indexes("chat_step_thinking")}
    engine.dispose()

    table = ChatStepThinkingRecord.__table__
    assert columns == {column.name for column in table.columns}
    assert indexes == {index.name for index in table.indexes}
