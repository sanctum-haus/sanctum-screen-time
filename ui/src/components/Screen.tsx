/*
 * Screen — the frame of every screen that shows the engine's truth: the
 * title, a banner for each thing that went wrong, and the content.
 *
 * After the first answer a failed fetch does not empty the screen. The last
 * truth stays, with the banner above it: what stands here can be old. A
 * refused action does not hide that.
 */

import type { ReactNode } from 'react';
import type { ApiError } from '../api';
import { t } from '../i18n';
import type { Names } from '../names';
import { ErrorBanner } from './ErrorBanner';

export interface ScreenProps<T> {
  title: string;
  /** What useTruth returned. */
  source: {
    truth: T | null;
    loadError: ApiError | null;
    actionError: ApiError | null;
    clearActionError: () => void;
    refresh: () => Promise<void>;
  };
  names?: Names | undefined;
  /** An open sheet covers the screen, and shows a refused action itself. */
  sheetOpen?: boolean;
  children: (truth: T) => ReactNode;
}

export function Screen<T>({ title, source, names, sheetOpen = false, children }: ScreenProps<T>) {
  const { truth, loadError, actionError, clearActionError, refresh } = source;
  // One cut network stops the tap and the fetch after it. That is one message.
  const sameCause = loadError !== null && actionError?.kind === 'network';
  const refused = sheetOpen || sameCause ? null : actionError;
  return (
    <section className="screen">
      <h1 className="screen-title">{title}</h1>
      <div className="banners">
        {refused !== null && (
          <ErrorBanner error={refused} names={names} onDismiss={clearActionError} />
        )}
        {loadError !== null && <ErrorBanner error={loadError} onRetry={() => void refresh()} />}
      </div>
      {truth !== null
        ? children(truth)
        : loadError === null && <p className="screen-placeholder">{t('common.loading')}</p>}
    </section>
  );
}
