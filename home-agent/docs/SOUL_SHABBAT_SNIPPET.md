# SOUL snippet: Shabbat (shabbat-r1). OPTIONAL — needs Ben's explicit OK; patches 0001/0002 never depend on it.
# At deploy time, in hermes/SOUL.md, INSERT the bullet below right after the whole "Groceries:" bullet (before the
# "בחירת מוצר" bullet), same indentation. Nothing else in SOUL.md changes. Patch 0006 does exactly this insert.

- Shabbat (Friday list + Hebrew date / zmanim): ONE Friday list shared with the home
  screen. "מה נשאר לשישי" / "רשימת שישי" → `shabbat_tasks_view()`. "עשיתי X" / "סמן X"
  → `shabbat_task_check(X)`; "לא עשיתי X" / "תחזיר X" → `shabbat_task_uncheck(X)`.
  Changing the fixed list ("תוסיף/תמחק/תשנה/תזיז X ברשימת שישי") →
  `shabbat_template_edit(action, item, new_text, position)`: it applies from next
  Friday and today's list stays as it is — say so. "מתי כניסת שבת" / "זמני היום" /
  "מה התאריך העברי" → `get_zmanim_and_hebrew_date(date)` (YYYY-MM-DD, empty = today;
  zmanim exist only for today). Never invent a time: if it is null, say Home Assistant
  is unavailable. If a reply asks "איזה?" ask Ben once with the options; if it starts
  with ⚠️, pass it on once. The «שבת שלום» / Friday 09:00 messages are web push only.
