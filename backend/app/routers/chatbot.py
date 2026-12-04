import logging
import os
from datetime import date, datetime
from typing import Annotated, List

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, StringConstraints
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import (
    AppRole, Appointment, AppointmentStatus, AvailabilitySlot, Lecturer, Profile, UserRole,
)
from app.security import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter()

ACTIVE = (
    AppointmentStatus.pending,
    AppointmentStatus.approved,
    AppointmentStatus.cancellation_requested,
    AppointmentStatus.rescheduling_requested,
)


class ChatRequest(BaseModel):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class ChatReply(BaseModel):
    answer: str
    suggestions: List[str] = []


def _get_user_appointments(
    db: Session, user_id, limit: int = 10, *, upcoming: bool = False
) -> List[Appointment]:
    query = db.query(Appointment).filter(
        (Appointment.student_id == user_id) | (Appointment.lecturer_id == user_id)
    )
    if upcoming:
        now = datetime.now()
        query = query.filter(
            Appointment.status.in_(ACTIVE),
            or_(
                Appointment.appointment_date > now.date(),
                and_(
                    Appointment.appointment_date == now.date(),
                    Appointment.start_time > now.time(),
                ),
            ),
        ).order_by(Appointment.appointment_date, Appointment.start_time)
    else:
        query = query.order_by(Appointment.appointment_date.desc(), Appointment.start_time.desc())
    return query.limit(limit).all()


def _get_open_slots(db: Session, limit: int = 10) -> List[str]:
    today = date.today()
    now_time = datetime.now().time().replace(tzinfo=None)
    rows = (
        db.query(AvailabilitySlot, Lecturer, Profile)
        .join(Lecturer, Lecturer.id == AvailabilitySlot.lecturer_id)
        .join(Profile, Profile.id == Lecturer.id)
        .filter(AvailabilitySlot.slot_date >= today)
        .order_by(AvailabilitySlot.slot_date, AvailabilitySlot.start_time)
        .limit(40)
        .all()
    )
    results: List[str] = []
    for slot, lecturer, profile in rows:
        if slot.slot_date == today and slot.start_time <= now_time:
            continue
        booked = db.query(Appointment.id).filter(
            or_(
                and_(Appointment.slot_id == slot.id, Appointment.status.in_(ACTIVE)),
                and_(
                    Appointment.reschedule_slot_id == slot.id,
                    Appointment.status == AppointmentStatus.rescheduling_requested,
                ),
            )
        ).first()
        if not booked:
            results.append(
                f"{lecturer.title} {profile.full_name} ({lecturer.department}): "
                f"{slot.slot_date.isoformat()} {slot.start_time.strftime('%H:%M')}-"
                f"{slot.end_time.strftime('%H:%M')} ({slot.location})"
            )
        if len(results) >= limit:
            break
    return results


def _build_llm_context(db: Session, current_user: Profile, role: AppRole) -> str:
    appts = _get_user_appointments(db, current_user.id, limit=10)
    appt_lines = []
    for item in appts:
        status_text = item.status.value if hasattr(item.status, "value") else str(item.status)
        appt_lines.append(
            f"- {item.ref_code or str(item.id)[:8]} | {item.appointment_date.isoformat()} "
            f"{item.start_time.strftime('%H:%M')}-{item.end_time.strftime('%H:%M')} | "
            f"Status: {status_text} | Location: {item.location} | Purpose: {item.purpose}"
        )

    open_slots = _get_open_slots(db, limit=10)

    lecturers = (
        db.query(Lecturer, Profile)
        .join(Profile, Profile.id == Lecturer.id)
        .all()
    )
    lec_lines = [
        f"- {lec.title} {prof.full_name} ({lec.department}) — Specialisation: {lec.specialization}"
        for lec, prof in lecturers
    ]

    return (
        f"Today's date: {date.today().isoformat()}\n"
        f"Signed-in user: {current_user.full_name} ({current_user.email}), role: {role.value}\n\n"
        f"User's own appointments (most recent first):\n"
        + ("\n".join(appt_lines) if appt_lines else "- None")
        + "\n\nCurrently open future consultation slots:\n"
        + ("\n".join(f"- {s}" for s in open_slots) if open_slots else "- None currently open")
        + "\n\nFCSIT Lecturers:\n"
        + ("\n".join(lec_lines) if lec_lines else "- None")
    )


def _call_gemini(question: str, context: str, api_key: str, model: str) -> str | None:
    system_prompt = (
        "You are UMAppoint Assistant, the helpful support assistant for the Universiti Malaya "
        "FCSIT consultation booking portal (UMAppoint).\n"
        "Rules:\n"
        "1. Answer ONLY using the live database context below and UMAppoint workflow rules.\n"
        "2. Workflow: Students book slots in Find Lecturers; lecturers approve/reject/complete in "
        "Booking Requests & My Schedule; students can request cancellation or reschedule in My Appointments.\n"
        "3. NEVER invent appointments, slots, or lecturer details that are not in the context.\n"
        "4. NEVER disclose another student's private appointments.\n"
        "5. Keep answers concise, accurate, and friendly (under 150 words). Use plain language, "
        "short paragraphs, and simple bullets. Only give instructions that fit the actor's role.\n\n"
        f"LIVE DATABASE CONTEXT:\n{context}"
    )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": question}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 350},
    }
    try:
        res = httpx.post(
            url,
            headers={"x-goog-api-key": api_key},
            json=payload,
            timeout=25.0,
        )
        res.raise_for_status()
        data = res.json()
        candidates = data.get("candidates") or []
        if not candidates:
            return None
        parts = (candidates[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts).strip()
        return text or None
    except Exception as exc:
        logger.warning("Gemini API call failed, falling back to rule-based reply: %s", type(exc).__name__)
        return None


def _appointment_workflow_reply(
    question: str, db: Session, current_user: Profile, role: AppRole
) -> ChatReply | None:
    if role == AppRole.lecturer:
        cancellation = (
            "Open Booking Requests and select the student's cancellation request. "
            "Choose Confirm cancellation or Keep appointment."
        )
        reschedule = (
            "Open Booking Requests and choose Approve new time or Decline new time on the student's "
            "request. Declining keeps the original appointment. If there's no request yet, ask "
            "the student to submit one."
        )
    else:
        cancellation = (
            "Open My Appointments and choose Request cancellation on a pending or approved booking. "
            "Enter a reason and wait for the lecturer's response."
        )
        reschedule = (
            "Open My Appointments and choose Request reschedule on an approved booking. "
            "Select a new slot and submit a reason for lecturer approval."
        )

    if "cancel" in question:
        return ChatReply(
            answer=cancellation,
            suggestions=["How do I check my appointment status?", "Show available slots"],
        )

    if any(term in question for term in ("reschedule", "rescheduling", "change time", "change appointment")):
        return ChatReply(
            answer=reschedule,
            suggestions=["Show available slots", "What does pending mean?"],
        )

    nouns = ("appointment", "booking", "consultation")
    if not ("upcoming" in question and any(noun in question for noun in nouns)):
        return None

    records = _get_user_appointments(db, current_user.id, limit=5, upcoming=True)
    if not records:
        return ChatReply(
            answer="You have no upcoming appointments.",
            suggestions=["Show available slots"],
        )

    lines = []
    for item in records:
        status = item.status.value.replace("_", " ").capitalize()
        day = f"{item.appointment_date:%a}, {item.appointment_date.day} {item.appointment_date:%b %Y}"
        start = item.start_time.strftime("%I:%M %p").lstrip("0")
        end = item.end_time.strftime("%I:%M %p").lstrip("0")
        ref = item.ref_code or str(item.id)[:8]
        details = f"- **{ref}** · {day}, {start}–{end} · {status}"
        if item.location:
            details += f" · {item.location}"
        lines.append(details)
    return ChatReply(
        answer="Here are your next upcoming appointments:\n\n" + "\n".join(lines),
        suggestions=["What does pending mean?", "Show available slots"],
    )


def _rule_based_reply(question: str, db: Session, current_user: Profile) -> ChatReply:
    if any(term in question for term in ("my appointment", "my booking", "booking status")):
        records = _get_user_appointments(db, current_user.id, limit=5)
        if not records:
            return ChatReply(
                answer="There are no appointments linked to your account yet.",
                suggestions=["Show available slots", "How do I book an appointment?"],
            )
        lines = []
        for item in records:
            date_text = item.appointment_date.isoformat()
            start_text = item.start_time.strftime("%H:%M")
            end_text = item.end_time.strftime("%H:%M")
            status_text = item.status.value if hasattr(item.status, "value") else str(item.status)
            lines.append(
                f"{item.ref_code or str(item.id)[:8]} — {date_text}, {start_text}-{end_text}: "
                f"{status_text.replace('_', ' ').title()}"
            )
        return ChatReply(
            answer="Here are your latest appointments:\n" + "\n".join(lines),
            suggestions=["What does pending mean?", "Show available slots"],
        )

    if any(term in question for term in ("available", "availability", "free slot", "open slot")):
        results = _get_open_slots(db, limit=5)
        if not results:
            return ChatReply(
                answer="I couldn't find any open future consultation slots right now. Please check the lecturer directory again later.",
                suggestions=["How do I book an appointment?", "How do I contact a lecturer?"],
            )
        return ChatReply(
            answer="Here are up to five currently open consultation slots:\n" + "\n".join(results),
            suggestions=["How do I book an appointment?", "What does pending mean?"],
        )

    if "pending" in question or "status" in question:
        return ChatReply(
            answer="Pending means your booking request has been submitted and is awaiting the lecturer's decision. Approved means the consultation is confirmed. Rejected means the lecturer declined the request. Completed means the consultation has taken place.",
            suggestions=["How do I book an appointment?", "Show available slots"],
        )

    if any(term in question for term in ("book", "booking", "appointment", "consultation")):
        return ChatReply(
            answer="To book a consultation, sign in as a student, open Find Lecturers, choose a lecturer with an open slot, select the slot, enter a consultation purpose, and submit. Your request will appear as Pending until the lecturer responds.",
            suggestions=["Show available slots", "What does pending mean?", "How do I cancel?"],
        )

    if any(term in question for term in ("lecturer", "find", "search")):
        return ChatReply(
            answer="Open Find Lecturers to search by lecturer name, department, or specialisation. Each lecturer profile shows their department, specialisation, consultation information and available slots.",
            suggestions=["Show available slots", "How do I book an appointment?"],
        )

    return ChatReply(
        answer="I'm the UMAppoint help assistant. I can explain booking steps and appointment statuses, or retrieve currently open consultation slots from the UMAppoint database. I don't make booking decisions or change appointments for you.",
        suggestions=["How do I book an appointment?", "Show available slots", "What does pending mean?"],
    )


@router.post("/message", response_model=ChatReply)
def chat_message(
    req: ChatRequest,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Authenticated UMAppoint assistant.

    Uses Google Gemini with live PostgreSQL context when GEMINI_API_KEY is configured,
    and falls back deterministically to rule-based FAQ/database responses otherwise.
    """
    question = req.message.lower()
    role = (
        db.query(UserRole.role).filter(UserRole.user_id == current_user.id).limit(1).scalar()
        or AppRole.student
    )
    workflow_reply = _appointment_workflow_reply(question, db, current_user, role)
    if workflow_reply is not None:
        return workflow_reply

    api_key = (os.getenv("GEMINI_API_KEY") or settings.gemini_api_key).strip()
    model = (os.getenv("GEMINI_MODEL") or settings.gemini_model or "gemini-flash-lite-latest").strip()

    if api_key:
        context = _build_llm_context(db, current_user, role)
        llm_answer = _call_gemini(req.message, context, api_key, model)
        if llm_answer:
            return ChatReply(
                answer=llm_answer,
                suggestions=["Show my upcoming appointments", "Show available slots", "How do I reschedule?"],
            )

    return _rule_based_reply(question, db, current_user)
