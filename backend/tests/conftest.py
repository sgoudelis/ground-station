# Copyright (c) 2025 Efstratios Goudelis
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

"""
Pytest configuration and fixtures for the Ground Station test suite.
"""

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from common.loginthrottle import login_throttle
from db.models import Base


@pytest.fixture(autouse=True)
def fresh_login_throttle():
    """Sign-in attempts counted in one test must not throttle the next."""
    login_throttle.reset()


@pytest.fixture(autouse=True)
def deployment_test_environment(monkeypatch):
    """Keep event requests from tests distinct from normal deployments."""
    monkeypatch.setenv("GS_ENVIRONMENT", "test")


@pytest_asyncio.fixture
async def db_engine():
    """Create an in-memory SQLite database engine for testing."""
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    yield engine

    await engine.dispose()


@pytest_asyncio.fixture
async def db_session(db_engine):
    """Create a database session for each test."""
    async_session = async_sessionmaker(
        db_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )

    async with async_session() as session:
        yield session
        await session.rollback()


@pytest.fixture
def needs_decoder():
    """Skip a test where a decoder it uses cannot be loaded, as without GNU Radio."""

    def check(name):
        from pipeline.registries.decoderregistry import decoder_registry

        reason = decoder_registry.get_unavailable_reason(name)
        if reason:
            pytest.skip(f"the {name} decoder cannot be loaded here: {reason}")

    return check
