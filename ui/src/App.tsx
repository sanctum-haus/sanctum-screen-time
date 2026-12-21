/*
 * App shell — 5 screens, bottom tab bar on phone / sidebar on wide
 * (plan File Structure). Home (Task 3), Device/Schedule/Activity (Task 4),
 * Settings (Task 5).
 */

import { useState } from 'react';
import { t, useLocale, type MessageKey } from './i18n';
import { Activity } from './screens/Activity';
import { Devices } from './screens/Device';
import { Home } from './screens/Home';
import { Schedule } from './screens/Schedule';
import { Settings } from './screens/Settings';

export type ScreenId = 'home' | 'devices' | 'schedule' | 'activity' | 'settings';

const SCREENS: { id: ScreenId; labelKey: MessageKey }[] = [
  { id: 'home', labelKey: 'nav.home' },
  { id: 'devices', labelKey: 'nav.devices' },
  { id: 'schedule', labelKey: 'nav.schedule' },
  { id: 'activity', labelKey: 'nav.activity' },
  { id: 'settings', labelKey: 'nav.settings' },
];

export function App() {
  // Subscribing here re-renders the whole shell on locale flip.
  useLocale();
  const [active, setActive] = useState<ScreenId>('home');

  return (
    <div className="app">
      <nav className="tabbar" aria-label={t('app.title')}>
        {SCREENS.map((s) => (
          <button
            key={s.id}
            type="button"
            className={s.id === active ? 'tab tab-active' : 'tab'}
            aria-current={s.id === active ? 'page' : undefined}
            onClick={() => setActive(s.id)}
          >
            {t(s.labelKey)}
          </button>
        ))}
      </nav>
      <main className="content">
        {active === 'home' && <Home />}
        {active === 'devices' && <Devices />}
        {active === 'schedule' && <Schedule />}
        {active === 'activity' && <Activity />}
        {active === 'settings' && <Settings />}
      </main>
    </div>
  );
}
