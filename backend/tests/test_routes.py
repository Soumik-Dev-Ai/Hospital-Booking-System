"""Tests for API routes."""

import pytest
from fastapi.testclient import TestClient

from main import app
from models import StaffUser, StaffRole, Doctor
from core.security import hash_password
import pytest_asyncio

@pytest_asyncio.fixture
async def db_session():
    from core.database import Base
    from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as db:
        yield db
    await engine.dispose()



@pytest.fixture
def client(db_session):
    """Create a test client with the test database injected."""
    from database import get_db as _get_db

    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[_get_db] = override_get_db
    test_client = TestClient(app)
    yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def sample_user():
    """Create a sample user."""
    return StaffUser(
        email="test@example.com",
        password_hash=hash_password("TestPass123"),
        full_name="Test User",
        role=StaffRole.ADMIN,
    )


class TestHealthEndpoint:
    def test_health(self, client):
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "healthy"


class TestAuthEndpoints:
    def test_login_success(self, client, sample_user, db_session):
        db_session.add(sample_user)

        response = client.post(
            "/api/v1/auth/login",
            json={"email": "test@example.com", "password": "TestPass123"},
        )
        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert data["role"] == "admin"
        assert data["full_name"] == "Test User"

    def test_login_invalid_password(self, client, sample_user, db_session):
        db_session.add(sample_user)

        response = client.post(
            "/api/v1/auth/login",
            json={"email": "test@example.com", "password": "wrongpassword"},
        )
        assert response.status_code == 401

    def test_login_invalid_email(self, client):
        response = client.post(
            "/api/v1/auth/login",
            json={"email": "nonexistent@example.com", "password": "TestPass123"},
        )
        assert response.status_code == 401

    @pytest.mark.parametrize("email", ["test@example.com", "nonexistent@example.com"])
    def test_retired_recovery(self, client, email):
        assert client.post("/api/v1/auth/forgot-password", json={"email": email}).status_code == 410


class TestPublicEndpoints:
    @pytest.mark.asyncio
    async def test_get_free_slots(self, client, db_session):

        doctor = Doctor(
            email="free@example.com", full_name="Example",
            specialty="General Practice",
        )
        db_session.add(doctor)
        await db_session.commit()
        await db_session.refresh(doctor)

        response = client.get(f"/api/v1/public/doctors/{doctor.id}/free-slots")
        assert response.status_code == 200
        slots = response.json()
        assert isinstance(slots, list)
        assert slots == []


class TestAdminEndpoints:
    def test_compliance_requires_admin(self, client):
        response = client.get("/api/v1/admin/patients/compliance")
        assert response.status_code == 401  # Not authenticated

    def test_workload_requires_admin(self, client):
        response = client.get("/api/v1/admin/doctors/workload")
        assert response.status_code == 401  # Not authenticated
