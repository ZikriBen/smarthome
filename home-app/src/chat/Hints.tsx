/** push-r1 (בלבוסטע decision 7): the old "notify me about approvals" hint is hidden. Push is now the account menu's «התראות» switch and
 *  covers the shopping list only; approvals keep going to Telegram. pwa-install-r1: the install prompt lives in בית (pwa-ui.tsx).
 *  Kept as a component (Chat.tsx renders it) so a later round can bring a hint back without touching the chat screen. */
export function ChatHints(_props: { pendingApprovals: number }) {
  return null;
}
