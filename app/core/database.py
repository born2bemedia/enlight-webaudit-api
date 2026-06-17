from functools import lru_cache

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine():
    settings = get_settings()
    db_url = settings.sqlalchemy_database_url
    connect_args = {"check_same_thread": False} if db_url.startswith("sqlite") else {}
    return create_async_engine(db_url, future=True, pool_pre_ping=True, connect_args=connect_args)


@lru_cache
def get_session_factory():
    return async_sessionmaker(get_engine(), expire_on_commit=False, class_=AsyncSession)


async def get_db_session():
    session_factory = get_session_factory()
    async with session_factory() as session:
        yield session


async def init_models():
    from app.models.db_models import SiteReportJob

    _ = SiteReportJob
    async with get_engine().begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
