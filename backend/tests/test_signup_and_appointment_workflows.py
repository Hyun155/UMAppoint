from datetime import date, datetime, time, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import engine, get_db
from app.models import Appointment, AppointmentStatus
from app.routers import appointments, chatbot
from main import app


@pytest.fixture
def workflow_client(monkeypatch):
    monkeypatch.setattr(appointments, "send_telegram_alert", lambda message: False)
    with engine.connect() as connection, connection.begin() as transaction:
        def test_db():
            with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
                yield session

        monkeypatch.setitem(app.dependency_overrides, get_db, test_db)
        with TestClient(app) as client:
            yield client, connection
        transaction.rollback()


def register(client, role):
    data = {
        "email": f"qa-{role}-{uuid4().hex[:8]}@example.org",
        "password": "Workflow-test-password1!",
        "full_name": f"Test {role}",
        "role": role,
        "department": "Test department",
        "matric_no": "QA123",
        "programme": "Test programme",
    }
    response = client.post("/api/auth/register", json=data)
    assert response.status_code == 201, response.text
    account = response.json()
    return data, UUID(account["user_id"]), {"Authorization": f"Bearer {account['token']}"}


@pytest.mark.parametrize(("role", "field", "expected"), [
    ("student", "matric_no", "QA123"),
    ("lecturer", "department", "Test department"),
])
def test_signup_creates_role_profile_and_login(workflow_client, role, field, expected):
    client, _ = workflow_client
    data, user_id, headers = register(client, role)

    profile = client.get("/api/auth/me", headers=headers)
    assert profile.status_code == 200
    assert profile.json()["role"] == role
    assert profile.json()[field] == expected

    login = client.post("/api/auth/login", json={"email": data["email"], "password": data["password"]})
    assert login.status_code == 200
    assert login.json()["user_id"] == str(user_id)

    duplicate = client.post("/api/auth/register", json={**data, "email": data["email"].upper()})
    assert duplicate.status_code == 409


def test_reserved_reschedule_slot_cannot_be_deleted(workflow_client):
    client, _ = workflow_client
    _, _, student = register(client, "student")
    _, _, lecturer = register(client, "lecturer")
    slot_date = (date.today() + timedelta(days=1)).isoformat()
    slots = []
    for start, end in [("09:00", "09:30"), ("10:00", "10:30")]:
        response = client.post("/api/lecturers/slots", headers=lecturer, json={
            "slot_date": slot_date, "start_time": start, "end_time": end, "location": "Test room",
        })
        assert response.status_code == 201
        slots.append(response.json()["id"])

    booking = client.post("/api/appointments", headers=student, json={
        "slot_id": slots[0], "purpose": "Test consultation",
    })
    assert booking.status_code == 201
    appointment = f"/api/appointments/{booking.json()['id']}"
    assert client.patch(f"{appointment}/status", headers=lecturer,
                        json={"status": "approved"}).status_code == 200
    request = client.post(f"{appointment}/reschedule-request", headers=student, json={
        "slot_id": slots[1], "reason": "Test reschedule",
    })
    assert request.status_code == 200
    assert client.delete(f"/api/lecturers/slots/{slots[1]}", headers=lecturer).status_code == 409
    approval = client.patch(f"{appointment}/status", headers=lecturer, json={"status": "approved"})
    assert approval.status_code == 200
    assert approval.json()["slot_id"] == slots[1]


def test_chat_uses_authoritative_upcoming_list_and_role_instructions(workflow_client, monkeypatch):
    client, connection = workflow_client
    _, student_id, student = register(client, "student")
    _, lecturer_id, lecturer = register(client, "lecturer")
    _, other_student_id, _ = register(client, "student")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    def unexpected_provider_call(*args, **kwargs):
        pytest.fail("Appointment lists and role-specific instructions should come from the app")

    monkeypatch.setattr(chatbot.httpx, "post", unexpected_provider_call)
    today = date.today()
    timestamp = datetime.now().isoformat()
    with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
        for prefix, offset, status, owner in [
            ("PAST", -1, AppointmentStatus.approved, student_id),
            ("CANCELLED", 1, AppointmentStatus.cancelled, student_id),
            ("LATER", 3, AppointmentStatus.approved, student_id),
            ("NEXT", 1, AppointmentStatus.pending, student_id),
            ("OTHER", 1, AppointmentStatus.pending, other_student_id),
        ]:
            session.add(Appointment(
                ref_code=f"{prefix}-{uuid4().hex[:8]}", student_id=owner, lecturer_id=lecturer_id,
                appointment_date=today + timedelta(days=offset), start_time=time(14, 30),
                end_time=time(15, 0), location="Test room", purpose="Test meeting", status=status,
                created_at=timestamp, updated_at=timestamp,
            ))
        session.commit()

    def ask(headers, message):
        response = client.post("/api/chat/message", headers=headers, json={"message": message})
        assert response.status_code == 200
        return response.json()["answer"]

    listing = ask(student, "Show my upcoming appointments")
    assert listing.index("NEXT-") < listing.index("LATER-")
    assert "2:30 PM–3:00 PM" in listing
    assert all(ref not in listing for ref in ("PAST-", "CANCELLED-", "OTHER-"))
    assert "OTHER-" in ask(lecturer, "Show my upcoming appointments")
    assert "Request reschedule" in ask(student, "How do I reschedule my appointment?")
    lecturer_reschedule = ask(lecturer, "How do I reschedule?")
    assert "Booking Requests" in lecturer_reschedule and "Approve new time" in lecturer_reschedule
    assert "Find Lecturers" not in lecturer_reschedule
    assert "Request cancellation" in ask(student, "How do I cancel my appointment?")
    assert "Keep appointment" in ask(lecturer, "How do I cancel?")
