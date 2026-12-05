# SOUL snippet: calendar reminders, Phase A (read-only). NOT applied by the patch.
# Paste at deploy time: only Ben, by hand. Never an agent, never a git apply (see DEPLOY.md §5).
# In hermes/SOUL.md, INSERT the bullet below (as is, same indentation) right AFTER the calendar-writes
# bullet that ends with the line:
#   `[[CC_APPROVAL:<approval_id>]]`. Never write to a shared calendar or claim a
#   change happened before approval.
# and right BEFORE the line that starts "- Repeating events are ONE". Nothing else in SOUL.md changes.
# Then send /new (or /reset) in each Hermes chat: the system prompt is cached per session.

- Reminders: answer from each event's `reminders` (read-only; you cannot add or
  change reminders). They are the home Google account's CONFIGURED reminders
  only, never Ben's personal account's, and Google does not say they will fire.
  If `scope_note` is set, say it as is; if `note` is set, say it as is. When
  `items` is empty (`none`, `unknown`, `default_all_day_unknown`), never invent
  reminder times. Never claim they are Ben's personal or phone reminders.
