import os

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

# Supply credentials through the process environment only.
engine = create_engine(os.environ["DATABASE_URL"], poolclass=NullPool, hide_parameters=True)
with engine.connect() as connection:
    context.configure(connection=connection, transactional_ddl=True)
    with context.begin_transaction():
        context.run_migrations()
