"""The minute polling loop that fires due reminders.

SQLite is the source of truth: each tick queries all unsent occurrences whose time has
passed and sends them, marking each sent only after a successful send. This is what
makes the bot restart-safe — after an outage the first tick fires everything overdue
(late, never lost), and the ``sent`` flag prevents duplicates. Messages are localized
to each recipient's language.
"""

from __future__ import annotations

import logging

from telegram.error import Forbidden
from telegram.ext import ContextTypes

from . import db, i18n
from .scheduling import (
    EXPIRED_RETENTION,
    MONTHLY_OFFSETS,
    is_quiet_time,
    next_monthly_due,
    next_note_ping,
    next_weekly_due,
    plan_occurrences,
    utcnow,
)

logger = logging.getLogger(__name__)


def roll_recurring(
    conn, reminder_id: int, due_at_utc_str: str, anchor_day: int, recurrence: str,
    tz_name: str, now_utc,
):
    """Advance a due recurring reminder to its next cycle; return the new deadline (UTC).

    Computes the next deadline (DST-correct, catching up past several cycles if needed)
    and plans that cycle's pings, persisting both atomically. Monthly reminders clamp to
    the month's length and ping 48h/24h ahead plus on the day; weekly reminders repeat
    every 7 days and ping 24h/2h ahead, like one-shot reminders.
    """
    prev_due = db.from_db(due_at_utc_str)
    if recurrence == "weekly":
        next_due = next_weekly_due(prev_due, tz_name, now_utc)
        occurrences = plan_occurrences(next_due, now_utc, tz_name)
    else:
        next_due = next_monthly_due(prev_due, anchor_day, tz_name, now_utc)
        occurrences = plan_occurrences(next_due, now_utc, tz_name, MONTHLY_OFFSETS)
    db.advance_recurring(conn, reminder_id, next_due, occurrences)
    return next_due


def roll_note(conn, reminder_id: int, due_at_utc_str: str, tz_name: str, now_utc):
    """Advance a note reminder to its next periodic nudge; return the new time.

    A note's ``due_at_utc`` is simply its next nudge, with a single occurrence at that
    same time.
    """
    next_fire = next_note_ping(db.from_db(due_at_utc_str), tz_name, now_utc)
    db.advance_recurring(conn, reminder_id, next_fire, [("note", next_fire)])
    return next_fire


def _is_quiet_for(row, now_utc) -> bool:
    """True if it is currently night (quiet hours) for the ping's recipient."""
    try:
        return is_quiet_time(now_utc, row["timezone"])
    except ValueError:  # unknown stored timezone — don't hold the ping forever.
        return False


def select_pings(due_rows: list, now_utc) -> tuple[list, list]:
    """Split the due occurrences into ``(to_send, superseded)``.

    Pings are planned outside quiet hours, but one can still come due at night: the bot
    was down when it should have fired, a send failed and is being retried, or the user
    changed timezone after it was planned. Those are *held* — left unsent and in neither
    list — so a later tick delivers them once the recipient's quiet hours end.

    Holding can pile up several pings for one reminder (e.g. a note that kept rolling
    overnight). Only the latest per reminder is sent; the earlier ones are returned as
    ``superseded`` so the caller marks them sent without messaging the user twice.
    """
    latest: dict = {}
    superseded: list = []
    for row in due_rows:  # ordered by fire time, soonest first
        if _is_quiet_for(row, now_utc):
            continue
        previous = latest.get(row["reminder_id"])
        if previous is not None:
            superseded.append(previous)
        latest[row["reminder_id"]] = row
    return list(latest.values()), superseded


def _format_ping(row) -> str:
    """Build the localized message text for one due occurrence."""
    lang = i18n.normalize_lang(row["language"])
    # Notes have no deadline — every nudge is a plain "don't forget".
    if row["recurrence"] == "note":
        return i18n.t(lang, "ping_note", text=row["text"])
    # The at-deadline fallback ping (label "0") reads "due now"; advance pings "coming up".
    if row["offset"] == "0":
        return i18n.t(lang, "ping_due_now", text=row["text"])
    due_str = i18n.format_when(db.from_db(row["due_at_utc"]), row["timezone"], lang)
    return i18n.t(lang, "ping_due_before", text=row["text"], due=due_str)


async def tick(context: ContextTypes.DEFAULT_TYPE) -> None:
    """JobQueue callback: send every due, unsent ping and mark it sent.

    Nothing is sent during a recipient's quiet hours — see :func:`select_pings`.

    Imports keyboards lazily to avoid a circular import with handlers at module load.
    """
    from .keyboards import reminder_actions

    conn = context.application.bot_data["db"]
    now = utcnow()
    due, superseded = select_pings(db.get_due_occurrences(conn, now), now)
    for row in superseded:
        db.mark_sent(conn, row["occurrence_id"])
    for row in due:
        lang = i18n.normalize_lang(row["language"])
        try:
            await context.bot.send_message(
                chat_id=row["chat_id"],
                text=_format_ping(row),
                reply_markup=reminder_actions(row["reminder_id"], lang, row["recurrence"]),
            )
        except Forbidden:
            # User blocked or deleted the chat — give up on this ping so it stops retrying.
            logger.warning("Chat %s blocked the bot; dropping ping %s",
                           row["chat_id"], row["occurrence_id"])
            db.mark_sent(conn, row["occurrence_id"])
        except Exception:  # noqa: BLE001 - transient send error; retry next tick.
            logger.exception("Failed to send occurrence %s; will retry", row["occurrence_id"])
        else:
            db.mark_sent(conn, row["occurrence_id"])

    # After sending due pings, roll any recurring reminder whose deadline has passed onto
    # its next cycle. Kept in the same tick so the whole mechanism is restart-safe.
    for rec in db.get_due_recurring(conn, now):
        try:
            if rec["recurrence"] == "note":
                roll_note(conn, rec["reminder_id"], rec["due_at_utc"], rec["timezone"], now)
            else:
                roll_recurring(conn, rec["reminder_id"], rec["due_at_utc"],
                               rec["anchor_day"], rec["recurrence"], rec["timezone"], now)
        except Exception:  # noqa: BLE001 - one bad reminder shouldn't stop the rest.
            logger.exception("Failed to roll recurring reminder %s", rec["reminder_id"])

    # Finally, delete one-shot reminders whose deadline passed the retention window.
    # Runs after the send loop, so even a long-overdue ping goes out before its
    # reminder can be purged.
    purged = db.purge_expired_reminders(conn, now - EXPIRED_RETENTION)
    if purged:
        logger.info("Purged %d expired reminder(s)", purged)
