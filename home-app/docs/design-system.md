# Design system: Material 3 Expressive, Hebrew RTL

One design language for every module of Ben's home app (Hermes chat, login, status, launcher, downloads, Jellyfin, smart home, expenses, grocery). All screens are built only from `src/ds/` components and the patterns in `src/ds/patterns.css`; screens contain no one-off visual styling beyond layout (`stack`, `grid`, `row`).

## 1. Principles
1. **Tonal, not shadowed.** Hierarchy comes from surface-container levels (lowest → highest), not drop shadows. Shadows only on floating layers (FAB, menus, snackbar, dialogs).
2. **Shape carries meaning.** M3 Expressive's shape library is used for identity and severity: each severity has its own shape (below), so status is readable without colour. Shapes morph in the loading indicator; pressed buttons and tiles "squish" to a smaller corner radius (spring motion).
3. **Status is never colour-only.** Every status shows container colour, an icon and a word ("לא זמין", "איטי", "תקין").
4. **Hebrew first, mixed content isolated.** `dir="rtl" lang="he"`; English, numbers with units, file names, commands and code are isolated (`<bdi>`, `dir="ltr"`), never left to the Unicode bidi algorithm.
5. **Example data is labelled.** Every screen with mock data shows the tertiary "נתוני דוגמה" tag.

## 2. Tokens
| Group | File | Notes |
|---|---|---|
| Colour | `src/ds/tokens.color.css` (generated) | `npm run tokens`. Seed **#2E6A8E** ("Kinneret blue"), `SchemeTonalSpot`, spec **2025** (the M3 Expressive colour spec), light + dark. Custom roles `success` (#2F8F46) and `warning` (#C98A00) are harmonised to the seed with `Blend.harmonize` and get full container/on-container pairs. |
| Type | `src/ds/tokens.css` | **Rubik Variable** (bundled via `@fontsource-variable/rubik`, Hebrew + Latin). Full M3 type scale (display → label), emphasized weight 600. `font-variant-numeric: tabular-nums` on all numbers (`.num`, meters, stats, tables). |
| Shape | `tokens.css` + `src/ds/shapes.ts` | Corner scale none / xs 4 / s 8 / m 12 / l 16 / l-increased 20 / xl 28 / xl-increased 32 / xxl 48 / full. Expressive shapes as polar functions → SVG paths: circle, cookie4/6/9, sunny, burst, clover4, square (superellipse), pentagon, gem. |
| Spacing | `tokens.css` | 4-pt grid; margins 16 (compact) / 24 (expanded); gaps 8/12/16/24. |
| Motion | `tokens.css` | M3 Expressive springs approximated as `cubic-bezier` + duration: `spring-fast/default/slow` × `spatial` (slight overshoot) / `effects` (no overshoot). Respect `prefers-reduced-motion`. |
| State | `tokens.css` + `.state` | Hover 8%, focus 10%, pressed 10% overlays of the content colour; focus ring 3px secondary. |

## 3. Status / severity mapping
| Health | Role | Container | Shape | Icon | Word |
|---|---|---|---|---|---|
| ok | `success` | success-container | circle | check_circle | תקין |
| degraded / slow | `warning` | warning-container | cookie4 | warning | איטי |
| down / failed | `error` | error-container | burst | error | לא זמין / נכשל |
| maintenance, unknown, read-only, resolved elsewhere | `neutral` | surface-container-highest | square | build / help | בתחזוקה / לא ידוע |
| info, in progress | `info` | primary-container | cookie9 | info / progress | — |
| needs Ben (approval, step-up auth) | `attention` | tertiary-container | sunny | shield_lock | ממתין לאישור |

Use `StatusContainer` (banner), `ShapeBadge` (leading visual), `.inline-status` (word chip) and `Meter role=` with these roles. The 2025 spec makes `error-container` vivid (#FA746F light); use it for real outages only, never decoration.

## 4. Components (`src/ds/index.ts`)
- **AppShell**: navigation bar on mobile (max 5 destinations, `mobile: true`), navigation rail ≥ 840px with the FAB on top. Logical properties, so it mirrors automatically in RTL. Modules not in the mobile bar are reached from the launcher (home).
- **TopAppBar**: title + subtitle line (connection state, freshness, example tag), actions, optional progress slot (indeterminate wavy linear while refreshing).
- **Button** filled/tonal/outlined/text/elevated, sizes xs/s/m, `square` for the expressive square shape; **ButtonGroup** (standard + connected; pressed item widens); **IconButton**; **Fab** (+extended, tonal).
- **Chip** assist/filter/suggestion/tool (tool chips show running/done/failed via icon and colour).
- **Segmented** (single-select, check icon on the selected segment).
- **Card** filled/elevated/outlined, `xl` corner. **List / ListItem** (standard and `segmented`: grouped items with 4px gaps and large outer corners, as in Google Home).
- **StatusContainer**, **ShapeBadge**, **LinearProgress** (wavy by default; determinate and indeterminate), **CircularProgress** (wavy option, used as OTP countdown), **LoadingIndicator** (shape morph, contained variant).
- **TextField** (filled, leading icon, trailing action, error and supporting text, `dir` for LTR fields).
- **Dialog**, **BottomSheet** (drag handle; mobile conversation list), **Snackbar**.
- Data & home (`viz.tsx`): **Tile** (launcher), **DeviceTile** (Google-Home device: container fills when on, level bar for dimmers, unavailable state), **Poster** (tonal placeholder art + progress), **Switch**, **Stat** (big number + delta chip), **Meter**, **BarChart** (current period emphasised), **Donut** (gapped segments) + **Legend**, **Beats** (Uptime Kuma heartbeat strip).

## 5. RTL & bidi rules
- Layout uses logical properties only (`inline-start/end`, `block-*`). Never `left/right`.
- Directional icons mirror via the `MIRROR` set in `icons.ts` (arrow_back, send, open_in_new, trending_*, login/logout, receipt); others (play, check, download) do not.
- **Automatic isolation (`src/ds/bidi.tsx`).** Every ds component that renders text (Button, Chip, ListItem, TopAppBar, StatusContainer, Snackbar, Dialog, Tile, DeviceTile, Poster, Meter, Legend…) passes its string children through `bidi()`. That wraps each Latin/number run (with ₪ and units, merged across spaces, e.g. `Telegram Downloader`, `2,350 ms`, `₪113.40`) in `<bdi dir="ltr">`. It skips strings with no Hebrew, `code`, `pre`, inputs, elements that already have `dir`, and anything marked `data-nobidi`. Screen code can call `bidi(text)` or `<Bidi>` directly. For attributes (placeholder, aria-label, title) use `bidiAttr(s)`, which wraps it in FSI…PDI.
- Inputs: an empty textarea or input keeps `dir="rtl"` so the Hebrew placeholder lays out right (`dir=auto` on an empty field resolves to the placeholder's *first strong char* inconsistently, which caused "…Hermes-כתוב ל"). Switch to `dir="auto"` once there's text.
- Manual isolation, when not using ds components: `<bdi>` for names (Jellyfin, Telegram Downloader), `<bdi dir="ltr">` for numbers with Latin units (`2,350 ms`, `38 GiB`, `×2`), ranges (`27°/21°`) and paths (`/api/sessions`). The chat Markdown renderer does this automatically for inline code, links, numeric ranges and number+unit.
- File names: show the base name with `dir="auto"` and the extension as a separate label (`MKV · …`); otherwise "פרק 7.mp4" renders as "mp4.7".
- Code, commands and OTP-like digits are always LTR blocks with `text-align: left`.
- Charts read in the reading direction: first item at the start (right) edge, newest at the end (left). Heartbeat strips are LTR (newest on the left end, matching Kuma).
- Currency: `₪` prefix with the amount in one isolated run.

## 6. Accessibility
- Contrast: all on-* / container pairs come from the M3 generator (≥ 4.5:1 for text); checked in light and dark.
- Focus: visible 3px focus ring on all interactive elements; dialogs and sheets use `useFocusTrap` (`src/ds/focus.ts`). It moves focus in, cycles Tab inside, makes the background `inert`, closes on Esc, and restores focus to the opener. Sheets have a visible close button.
- Live regions: status changes announced via `aria-live=polite` (only changes, not every poll); chat thread is `role=log`; approval/OTP cards are `aria-live`.
- Meters expose `role=meter` + value; charts have `aria-label` summaries; device tiles are toggle buttons with `aria-pressed`.
- Chat: skip link to the composer; `<main>` landmark; thread `role=log` with `aria-live=off` plus one polite announcer (so streaming tokens aren't read one by one); each message is an `<article>` with an sr-only heading (sender + time); `/` focuses the composer; Esc stops a run.
- Touch targets ≥ 48px for primary actions; 40px minimum elsewhere.
- Motion: spring overshoot and shape rotation are disabled under `prefers-reduced-motion`.

## 7. Adding a module
1. Add a destination to `DESTS` in `src/AppM3.tsx` (`mobile: true` only if it earns a bottom-bar slot).
2. Create `src/screens/<Module>.tsx` using `TopAppBar` + `.page` + ds components; register it in `SCREENS`.
3. Map its states to the severity table above; add example tag; add screenshots to `scripts/m3-shots.mjs`.
