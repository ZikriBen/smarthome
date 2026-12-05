# מסך מצב שירותים (Services Status): הערת עיצוב

> אב-טיפוס, 24.10.2026. כל הנתונים במסך הם **נתוני דוגמה** (מסומנים בתג "נתוני דוגמה").
> שמות השירותים, הסטאקים והפורטים לקוחים מעותק של `~/smarthome` שנמצא על ה-box (`/workspace/hapoalim-dev`), ומ-`/workspace/nuc_review.md`.

## 1. מה ידוע על הסטאק האמיתי (מהקבצים על ה-box)
| סטאק (compose) | קונטיינרים | פורט/בדיקה |
|---|---|---|
| caddy | caddy | :8088→:80 (נתיבים `/`→Homarr, `/beszel`, `/kuma`, `/ha`) |
| homarr | homarr | :7575 |
| adguard | adguardhome | DNS + :3000/:8080 |
| home-agent | hermes, command-center, command-center-mcp, searxng | CC: `/health`, `/health/hermes` (בלי auth, רשת compose בלבד), `/v1/health`, `/v1/uptime-kuma/monitors` (עם auth) |
| jellyfin | jellyfin | :8096 |
| telegram-downloader / telegram-browser | | :8787 / :8788 |
| beszel | beszel (hub), beszel-agent | :8090 |
| uptime-kuma | uptime-kuma (v2), tailscale-kuma | :3001, `/metrics` (Prometheus, Basic עם API key) |
| speedtest-tracker, mail-rss-service | | :8765, :8000 |
| Home Assistant | VM ב-libvirt (192.168.122.119:8123) | |

- **doctor**: היחיד שמצאתי הוא `hermes doctor` (`docker compose run --rm --no-deps hermes doctor`, יש גם `--fix`). לא מצאתי סקריפט doctor נפרד ולא פורמט JSON. ההנחה במסך היא שיהיה wrapper שמריץ אותו לפי לוח זמנים ושומר JSON (ראו §4).
- כבר יש ב-Command Center adapter לקריאת Uptime Kuma (`command_center/uptime_kuma.py`, מפרסר `monitor_status`/`monitor_response_time` מ-`/metrics`) ומדדי host בסיסיים מ-`/host/proc`. כדאי לבנות עליהם.

## 2. ארכיטקטורת מידע (IA)
1. **באנר סיכום** (תמיד ראשון): תקין / חלק מהשירותים בבעיה / יש שירותים שלא זמינים. כולל ספירה לפי מצב, "עודכן לפני X" + שעה (Asia/Jerusalem) וכפתור רענון.
   מצב כללי = הגרוע ביותר מבין השירותים (`summarise()`): down > degraded/unknown > ok. maintenance לא מוריד את המצב הכללי.
2. **השרת** (Beszel): מעבד (+load), זיכרון, דיסק, טמפרטורה, uptime. סף: אזהרה 75% / קריטי 90% (דיסק 80/90, טמפ' 70/80°C). כל מד מציג גם מילה ואייקון, לא רק צבע.
3. **שירותים** מקובצים לפי סטאק (כניסה ורשת · Hermes ומרכז הבקרה · מדיה · בית חכם · ניטור). סטאק עם בעיה עולה למעלה, ובתוכו השירותים ממוינים מהגרוע לטוב. מתג "הכל / בעיות".
   בכל כרטיס: שם, תג מצב (אייקון+טקסט), הסבר קצר, זמן תגובה, זמינות 24 שעות, מצב הקונטיינר + מספר הפעלות מחדש, ופס heartbeats (30 בדיקות אחרונות, כשל מסומן בפסים ולא רק בצבע).
4. **תקלות**: פעילות קודם (משך עד עכשיו), ואחריהן תקלות שנפתרו ב-24 השעות האחרונות.
5. **בדיקות doctor**: מתי רץ לאחרונה, ולכל בדיקה: עבר / אזהרה / נכשל / דולג + פירוט.
6. **מקורות**: איזה upstream הצליח (Kuma, Beszel, doctor, Docker).

פריסה: במובייל עמודה אחת וסרגל טאבים תחתון (בית · מצב · הורדות · בית חכם · עוד). מ-900px יש side rail. מ-1100px שתי עמודות: ראשית (שרת ושירותים) וצדדית (תקלות ו-doctor), ובאנר ברוחב מלא.

## 3. מצבים
| מצב | התנהגות |
|---|---|
| loading (טעינה ראשונה) | skeleton עם `aria-busy`, טקסט "טוען…" לקוראי מסך |
| refreshing | הנתונים נשארים על המסך, אייקון הרענון מסתובב והכפתור מושבת |
| stale (snapshot ישן מ-2 דקות) או מקור אחד נפל | הודעה כתומה "הנתונים לא עודכנו לפני X / מקור לא זמין: Beszel". הבאנר הופך אפור עם "מצב אחרון ידוע: …" |
| offline, יש snapshot קודם | הודעה אדומה "אין חיבור – מוצגים נתונים אחרונים" + נסה שוב |
| offline / error בלי נתונים | כרטיס מלא: "אין חיבור לשרת הבית – בדוק רשת/Tailscale" או "ה-proxy החזיר שגיאה" + נסה שוב |
| maintenance | תג סגול "בתחזוקה" (מגיע מ-maintenance של Kuma) |

אפשר לבדוק כל מצב באב-טיפוס עם `?scenario=healthy|degraded|loading|stale|offline|error` ו-`&theme=light|dark`.

## 4. מקורות נתונים: backend proxy (BFF)
הדפדפן מדבר רק עם `GET /api/status` ו-`GET /api/status/stream` (SSE) באותו origin. הטוקנים נשארים בשרת בלבד.

```
browser ──/api/status──► home-app-api (container, read-only) ──► Uptime Kuma  /metrics (Basic API key)  או status-page JSON
                                                              ├─► Beszel hub (PocketBase REST: systems, system_stats, containers) עם משתמש read-only
                                                              ├─► doctor: קובץ JSON שנכתב ע"י cron/systemd timer
                                                              └─► Docker: docker-socket-proxy (GET containers בלבד), אופציונלי
```
- **Uptime Kuma**: עדיף `/metrics` עם API key (כבר עובד ב-Command Center), שנותן status ו-response_time לכל monitor. ל-heartbeats ול-uptime 24 שעות יש `/api/status-page/heartbeat/<slug>` (ציבורי ברמת status page), או לחלופין ה-socket.io API, שמסובך יותר. תגיות Kuma (tags) ימפו monitor לשירות ולסטאק.
- **Beszel**: PocketBase REST של ה-hub (`/api/collections/systems/records`, `system_stats`) עם משתמש ייעודי read-only. כולל CPU/mem/disk/temps ו-containers stats.
- **doctor**: wrapper (systemd timer כל 15 דקות) שמריץ `hermes doctor` וכותב `doctor.json` = `{ source, ranAt, durationMs, checks:[{id,title,result,detail}] }`. אם הפלט טקסט בלבד, ה-wrapper מפרסר אותו.
- **incidents**: נגזרים בתוך ה-proxy ממעברי מצב (ok→down) ונשמרים ב-SQLite קטן, או מ-heartbeats של Kuma.
- החוזה הטיפוסי: `src/data/types.ts` (`StatusSnapshot`, `StatusSource`). יש `MockStatusSource` ו-`HttpStatusSource` (`?source=http`).
- אבטחה: ה-proxy read-only, בלי docker.sock RW, timeout קצר לכל upstream, ותשובה חלקית עם `sources[].ok=false` במקום 502 כולל.

## 5. רענון ו-push
- polling כל 30 שניות כשהטאב גלוי, עצירה כשהוא מוסתר (`visibilitychange`), ורענון מיידי ב-focus/online.
- SSE (`/api/status/stream`, event `snapshot`) כשיש. ה-proxy דוגם upstreams כל 15–30 שניות, cache משותף לכל הלקוחות.
- `aria-live="polite"` מכריז רק על **שינויי** מצב ("Jellyfin: לא זמין"), לא על כל poll.
- Service worker: app shell ב-cache-first. `/api/*` network-only, כי לא מגישים סטטוס ישן בשקט.
- בהמשך: Web Push (התראה כשהמצב הופך ל-down). דורש VAPID ו-HTTPS, ו-Tailscale מספק HTTPS.

## 6. נגישות
RTL מלא (`dir=rtl`, CSS logical properties), מספרים ומזהים ב-`<bdi>`, ניגודיות 4.5:1 לטקסט סטטוס בשתי ערכות הנושא, focus ring בולט, יעדי מגע מ-44px, skip link, `aria-current` בניווט, `role=meter` למדדים, ותמיכה ב-`prefers-reduced-motion`.

## 7. כיווני עיצוב חלופיים (24.10, אחרי משוב של בן)
אותם נתונים ואותו data layer (`useStatus`, `StatusSource`). כל כיוון הוא רכיב נפרד תחת `src/directions/`, ונפתח עם `?direction=gemara|board|swiss&scenario=degraded`. העיצוב המקורי נשאר בלי `direction`.
- **gemara**: Frank Ruhl Libre (גוף) ו-David Libre (הערות שוליים), דיו על נייר חם. השירותים כתובים כטקסט רץ ומקובצים לפי סטאק עם "דיבור המתחיל". הבעיות בדיו אדום, עם קו תחתון ומילת מצב ("אינו עונה", "מתעכב"), ועם אותיות הפניה (א, ב, ג) להערות בשוליים. בדסקטופ: עמוד מרכזי, מימין "הערות" ומדדי השרת, ומשמאל תקלות ו-doctor.
- **board**: לוח יציאות. IBM Plex Mono ו-IBM Plex Sans Hebrew, ענבר על כמעט-שחור, תא נפרד לכל תו (split-flap). שורות שבעייתיות הופכות לתאים מלאים (inverted), עם סימן `!`/`~`/`#` בעמודה נפרדת. בדסקטופ נוספות העמודות רציף, זמינות והערה.
- **swiss**: Heebo 900, מספר ענק, גריד של 4 ו-12 עמודות, קווים שחורים, פינות חדות, וצבע אחד בלבד (אדום אות #d40000). המצב מסומן ב-■/□ ובמילה.
