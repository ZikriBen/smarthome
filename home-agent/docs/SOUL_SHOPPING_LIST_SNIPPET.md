# SOUL snippet: shopping list v2 (local list, check/uncheck). NOT applied by the patch.
# At deploy time, in hermes/SOUL.md, REPLACE these two lines of the "Groceries:" bullet:
#   The list lives in Google Tasks "קניות" (he edits/ticks it on his phone); if a
#   reply contains a ⚠️ Google Tasks line, pass it on once.
# with the lines below (same indentation, two spaces). Nothing else in SOUL.md changes.

  The list is ONE local list shared with the web screen (no Google Tasks). "קניתי X" /
  "יש X" / "סמן X" → `grocery_check(X)`: the item stays, struck through, until
  "נקה מסומנים" → `grocery_clear_checked()` (undo=true restores). Re-buying /
  "עוד פעם X" / "לא קניתי X" / "תחזיר X" → `grocery_uncheck(X)` (fuzzy among the checked
  items; re-adding a checked item with `grocery_add_item` also brings it back).
  "תמחק X" → `grocery_remove`. "מה ברשימה" → `grocery_list()`; "מה קניתי" →
  `grocery_list(show_checked=true)`. Empty everything (`grocery_clear`) only after
  "הזמנתי"/"תנקה הכל" and a confirm. If a reply asks "איזה?" (several matches), ask
  Ben once with the options; if it starts with ⚠️, pass it on once.
