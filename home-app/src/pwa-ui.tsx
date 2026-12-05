import { Button, Icon, IconButton } from './ds';
import { useInstall } from './pwa';
import './ds/pwa.css';

/** «התקינו»: an M3 tonal button (top app bar of בית) shown ONLY when Chromium handed us a beforeinstallprompt, never in standalone,
 *  gone after appinstalled. prompt() is called from the click (user activation), once per event. */
export function InstallButton() {
  const inst = useInstall();
  if (!inst.canPrompt) return null;
  return <Button variant="tonal" icon="install_mobile" class="pwa-install" aria-label="התקינו את האפליקציה הבית" onClick={() => { void inst.install(); }}>התקינו</Button>;
}

/** iPhone/iPad Safari only (not standalone, not other iOS browsers / in-app browsers), dismissible (localStorage flag only).
 *  Two steps: Share, then «הוספה למסך הבית». Text is JSX text (textContent), the glyphs are the bundled Material Symbols. */
export function IosInstallBanner({ focusAfterClose }: { focusAfterClose?: string }) {
  const inst = useInstall();
  if (!inst.iosBanner) return null;
  const close = () => { inst.dismissIos(); requestAnimationFrame(() => (focusAfterClose ? document.getElementById(focusAfterClose) : null)?.focus()); };
  return <section class="pwa-ios" role="region" aria-labelledby="pwa-ios-title" data-pwa="ios-banner">
    <div class="pwa-ios-head">
      <span class="pwa-ios-badge" aria-hidden="true"><Icon name="install_mobile" /></span>
      <div class="pwa-ios-titles"><h2 id="pwa-ios-title">להתקין את הבית באייפון</h2><p>פותחים מהמסך הראשי, בלי סרגל הדפדפן.</p></div>
      <IconButton icon="close" label="סגירת ההסבר על ההתקנה" class="pwa-ios-close" onClick={close} />
    </div>
    <ol class="pwa-ios-steps">
      <li><span class="pwa-step-txt">מקישים על <b>שיתוף</b> בסרגל של ספארי</span><span class="pwa-step-ic"><Icon name="ios_share" label="סמל השיתוף" /></span></li>
      <li><span class="pwa-step-txt">בוחרים <b>«הוספה למסך הבית»</b></span><span class="pwa-step-ic"><Icon name="add_box" label="סמל ההוספה למסך הבית" /></span></li>
    </ol>
    <p class="pwa-ios-note">באפליקציה המותקנת צריך להתחבר עם Google פעם אחת.</p>
  </section>;
}
