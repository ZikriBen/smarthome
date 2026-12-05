/** nomock backstop (no import.meta here: also loaded by the node dev mock server). Every mock source calls markExample() when it is
 *  created; if example data ever renders (in ANY build) the app shows the "נתוני דוגמה" banner (ExampleBanner in AppM3), never silently. */
let example = false;
export const exampleShown = () => example;
export function markExample() {
  if (example) return; example = true;
  try { dispatchEvent(new CustomEvent('hk:example-data')); } catch { /* no window (unit tests) */ }
}
