# home-app (prototype)
PWA app shell for Ben's home server. First screen: services status. **Mock data only.**

```bash
npm install
npm run dev                      # http://localhost:5173/?scenario=degraded
npm run build && npm run preview # http://127.0.0.1:4173/ (service worker active)
npm run shots                    # screenshots/ (needs preview running, uses /usr/bin/google-chrome)
```
Query params: `scenario=healthy|degraded|loading|stale|offline|error`, `theme=light|dark`, `source=http` (real `/api/status` proxy).
`direction=gemara|board|swiss` renders one of the alternative visual directions (`src/directions/`, screenshots via `npm run shots:directions`).

Stack: Vite 5 + Preact + TypeScript, plain CSS with design tokens (CSS variables), hand-written SW + manifest.
- `src/data/types.ts`: typed contract (`StatusSnapshot`, `StatusSource`)
- `src/data/mock.ts`: example data/scenarios · `src/data/http.ts`: real adapter (fetch + SSE)
- `src/useStatus.ts`: polling/visibility/SSE hook · `src/components/StatusScreen.tsx`: the screen · `src/App.tsx`: shell + tabs
- `docs/services-status.md`: design note

## Material 3 Expressive version (default since 2026-10-24)
- Default app = `src/AppM3.tsx` (hash routes `#chat` (default), `#login`, `#status`, `#home`, `#media`, `#jellyfin`, `#smarthome`, `#expenses`, `#grocery`).
- Query params: `?theme=light|dark`, `?chat=default|empty|approval|otp|offline|reconnecting|error|telegram`, `?login=default|password|totp|error|locked|passkey`, `?scenario=degraded|healthy|stale|error|offline|loading` (status), `?scenario=locked` (expenses).
- Old prototype + gemara/board/swiss directions: `?legacy=1` / `?direction=…`.
- Design system: `src/ds/`, docs in `docs/design-system.md`; Hermes integration: `docs/hermes-chat.md`.
- **Real data path:** `?source=http` switches chat, login and status to the HTTP/SSE client against `/api/v1`. The dev mock proxy (`server/mock-api.ts`) runs inside `npm run dev` and `npm run preview` (disable with `HOME_APP_MOCK_API=0`). Mock-only login: `ben` / `demo-only`, TOTP `123456`. Contract: `docs/api-contract.md`, `docs/openapi.yaml`. E2E: `node scripts/chat-e2e.mjs`. `?hints=1` shows the install and notification prompts.
- Regenerate colours: `npm run tokens`. Screenshots: `npm run build && npm run preview` then `node scripts/m3-shots.mjs [filter]` and `node scripts/m3-overview.mjs`.
- **Live activity + streaming (phase 1):** `docs/hermes-chat.md` §7. Standalone demo: `npm run demo` → `dist-demo/hermes-chat-demo.html` (one file, no server, opens from file://); check with `node scripts/demo-check.mjs`. Roadmap: `docs/roadmap-chat.md`.
- **Image + PDF attachments (phase 2, PARKED):** behind `features.attachments` (`src/features.ts`, off by default, `?attach=1` turns it on). `docs/hermes-chat.md` §10, contract v1.2 (`/chat/uploads`). Code: `src/chat/Attach.tsx`, `src/chat/attachments.ts` (limits, Hebrew errors, PDF page count). E2E: `npm run e2e:attach` (fresh preview). Fixtures: `scripts/fixtures/`. The demo has a "צרף דוגמאות" button and also takes your own files (they stay in the browser).
