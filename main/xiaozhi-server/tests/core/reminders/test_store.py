import sqlite3
import time
from datetime import datetime, timedelta

from core.reminders.store import ReminderStore


def _s(tmp_path):
    return ReminderStore(str(tmp_path / "r.db"))


def test_add_rejects_past(tmp_path):
    s = _s(tmp_path)
    assert s.add("dev", "关火", time.time() - 60) == ""


def test_once_due_and_ack(tmp_path):
    s = _s(tmp_path)
    now = time.time()
    rid = s.add("dev", "关火", now + 1)
    assert [r["id"] for r in s.due("dev", now=now + 2)] == [rid]
    assert s.ack(rid, now=now + 2)
    assert s.due("dev", now=now + 3) == []


def test_daily_rolls_to_next_day(tmp_path):
    s = _s(tmp_path)
    base = (datetime.now() + timedelta(days=1)).replace(
        hour=8, minute=0, second=0, microsecond=0
    ).timestamp()
    rid = s.add("dev", "起床", base, repeat="daily")
    assert s.ack(rid, now=base + 5)
    row = s.list_pending("dev")[0]
    assert datetime.fromtimestamp(row["due_at"]).day == datetime.fromtimestamp(
        base
    ).day + 1


def test_weekdays_skip_weekend(tmp_path):
    s = _s(tmp_path)
    day = datetime.now() + timedelta(days=1)
    while day.weekday() != 4:  # next Friday
        day += timedelta(days=1)
    base = day.replace(hour=8, minute=0, second=0, microsecond=0).timestamp()
    rid = s.add("dev", "上班", base, repeat="weekdays")
    assert s.ack(rid, now=base + 5)
    row = s.list_pending("dev")[0]
    assert datetime.fromtimestamp(row["due_at"]).weekday() == 0


def test_weekly_selected_days(tmp_path):
    s = _s(tmp_path)
    day = datetime.now() + timedelta(days=1)
    while day.weekday() != 0:  # next Monday
        day += timedelta(days=1)
    base = day.replace(hour=8, minute=0, second=0, microsecond=0).timestamp()
    rid = s.add("dev", "跑步", base, repeat="weekly", weekdays=[1, 3, 5])
    assert s.ack(rid, now=base + 5)
    row = s.list_pending("dev")[0]
    assert datetime.fromtimestamp(row["due_at"]).weekday() == 2  # Wednesday


def test_monthly_31_falls_back_to_month_end(tmp_path):
    s = _s(tmp_path)
    day = datetime.now() + timedelta(days=1)
    while not (day.month == 1 and day.day == 31):
        day += timedelta(days=1)
    base = day.replace(hour=9, minute=0, second=0, microsecond=0).timestamp()
    rid = s.add("dev", "交租", base, repeat="monthly", day_of_month=31)
    assert s.ack(rid, now=base + 5)
    row = s.list_pending("dev")[0]
    assert datetime.fromtimestamp(row["due_at"]).day in (28, 29)


def test_yearly_nth_weekday(tmp_path):
    s = _s(tmp_path)
    year = datetime.now().year + 1
    # 找到次年 10 月第二个周二
    import calendar

    days = [week[1] for week in calendar.monthcalendar(year, 10) if week[1] != 0]
    base = datetime(year, 10, days[1], 9, 0).timestamp()
    rid = s.add(
        "dev", "纪念日", base, repeat="yearly_nth", month=10, nth=2, weekday=2
    )
    assert s.ack(rid, now=base + 5)
    row = s.list_pending("dev")[0]
    nxt = datetime.fromtimestamp(row["due_at"])
    expected_days = [
        week[1] for week in calendar.monthcalendar(year + 1, 10) if week[1] != 0
    ]
    assert (nxt.year, nxt.month, nxt.day) == (year + 1, 10, expected_days[1])


def test_stale_due_is_dropped(tmp_path):
    s = _s(tmp_path)
    rid = s.add("dev", "关火", time.time() + 60)
    conn = sqlite3.connect(str(tmp_path / "r.db"))
    conn.execute(
        "UPDATE reminders SET due_at=? WHERE id=?", (time.time() - 2400, rid)
    )
    conn.commit()
    conn.close()
    assert s.due("dev") == []
    assert s.list_pending("dev") == []


def test_cancel_by_text(tmp_path):
    s = _s(tmp_path)
    s.add("dev", "关火", time.time() + 600)
    s.add("dev", "喝水", time.time() + 600)
    assert s.cancel_by_text("dev", "关火") == 1
    assert [r["text"] for r in s.list_pending("dev")] == ["喝水"]


def test_device_id_is_case_insensitive(tmp_path):
    s = _s(tmp_path)
    rid = s.add("14:B5:CD:F8:00:A1", "喝水", time.time() + 0.1)
    assert [r["id"] for r in s.due("14:b5:cd:f8:00:a1", now=time.time() + 1)] == [rid]


def test_needs_line_only_looks_ahead_of_the_lead(tmp_path):
    s = _s(tmp_path)
    now = time.time()
    soon = s.add("dev", "喝水", now + 30)
    later = s.add("dev", "睡觉", now + 600)
    assert [r["id"] for r in s.needs_line(now=now)] == [soon]
    assert later not in [r["id"] for r in s.needs_line(now=now)]
    s.set_spoken_text(soon, "该喝水啦")
    assert s.needs_line(now=now) == []


def test_due_all_respects_the_retry_window(tmp_path):
    s = _s(tmp_path)
    now = time.time()
    rid = s.add("dev", "关火", now + 1)
    assert [r["id"] for r in s.due_all(now=now + 2)] == [rid]
    s.mark_pushed(rid, now=now + 2)
    assert s.due_all(now=now + 3) == []
    assert [r["id"] for r in s.due_all(now=now + 200)] == [rid]


def test_ack_clears_the_generated_line_and_push_marker(tmp_path):
    s = _s(tmp_path)
    base = (datetime.now() + timedelta(days=1)).replace(
        hour=8, minute=0, second=0, microsecond=0
    ).timestamp()
    rid = s.add("dev", "起床", base, repeat="daily")
    s.set_spoken_text(rid, "早上好，该起床了")
    s.mark_pushed(rid, now=base - 1)
    assert s.ack(rid, now=base + 5)
    row = s.list_pending("dev")[0]
    assert row["spoken_text"] is None
    assert row["pushed_at"] is None


def test_client_id_round_trip(tmp_path):
    s = _s(tmp_path)
    assert s.client_id("dev") == ""
    s.set_client_id("dev", "GID_X@@@14_b5@@@x")
    assert s.client_id("dev") == "GID_X@@@14_b5@@@x"


def test_poll_skips_a_reminder_that_was_already_pushed(tmp_path):
    s = _s(tmp_path)
    now = time.time()
    rid = s.add("dev", "关火", now + 1)
    s.mark_pushed(rid, now=now + 2)
    assert s.due("dev", now=now + 3) == []
    assert [r["id"] for r in s.due("dev", now=now + 200)] == [rid]
