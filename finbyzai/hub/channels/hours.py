"""Business hours of a gateway: working days, an open window (may pass midnight) and a Holiday List."""

from __future__ import annotations

from datetime import datetime, timedelta

import frappe
from frappe.utils import get_datetime, get_time, now_datetime

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def status(gateway, at: datetime | None = None) -> tuple[bool, str | None]:
	"""(is_open, closed_window). `closed_window` names the closed period `at` is in, the
	same text for all of it, so an away reply can be sent once per window. None when open."""
	at = get_datetime(at) if at else now_datetime()
	day = at.date()
	if gateway.holiday_list and _is_holiday(gateway.holiday_list, day):
		return False, f"holiday:{day}"
	working = [d.strip()[:3].title() for d in (gateway.working_days or ",".join(DAYS)).split(",") if d.strip()]
	if DAYS[day.weekday()] not in working:
		return False, f"off:{day}"
	if not (gateway.open_from and gateway.open_to):
		return True, None
	start, end, now = _minutes(gateway.open_from), _minutes(gateway.open_to), at.hour * 60 + at.minute
	if start < end:
		if start <= now < end:
			return True, None
		# before opening belongs to the window that began the evening before
		return False, f"closed:{day if now >= end else day - timedelta(days=1)}"
	# the window passes midnight: open from `start` to `end` next day
	if now >= start or now < end:
		return True, None
	return False, f"closed:{day}"


def _minutes(value) -> int:
	moment = get_time(value)
	return moment.hour * 60 + moment.minute


def _is_holiday(holiday_list: str, day) -> bool:
	if not frappe.db.exists("DocType", "Holiday"):
		return False
	return bool(frappe.db.exists("Holiday", {"parent": holiday_list, "holiday_date": day}))
