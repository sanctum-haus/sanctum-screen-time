/*
 * Screen — the frame of every screen that shows the engine's truth: the
 * title, one banner when something went wrong, and the content.
 *
 * After the first answer a failed fetch does not empty the screen. The last
 * truth stays, with the banner above it: what stands here can be old.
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
  const refused = sheetOpen ? null : actionError;
  return (
    <section className="screen">
      <h1 className="screen-title">{title}</h1>
      {refused !== null ? (
        <ErrorBanner error={refused} names={names} onDismiss={clearActionError} />
      ) : (
        loadError !== null && <ErrorBanner error={loadError} onRetry={() => void refresh()} />
      )}
      {truth !== null
        ? children(truth)
        : loadError === null && <p className="screen-placeholder">{t('common.loading')}</p>}
    </section>
  );
}
