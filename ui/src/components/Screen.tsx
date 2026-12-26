/*
 * Screen — the frame of every screen that shows the engine's truth: the
 * title, a banner for each thing that went wrong, and the content.
 *
 * After the first answer a failed fetch does not empty the screen. The last
 * truth stays, with the banner above it: what stands here can be old. A
 * refused action does not hide that. An open sheet covers the banners, so
 * sheetBanner gives it the one that counts.
 */

import type { ReactNode } from 'react';
import type { ApiError } from '../api';
import { t } from '../i18n';
import type { Names } from '../names';
import { ErrorBanner } from './ErrorBanner';

/** What can go wrong on a screen: a part of what useTruth returned. */
interface Wrong {
  /** The home's names, for a refusal that lists devices. */
  names: Names;
  loadError: ApiError | null;
  actionError: ApiError | null;
}

export interface ScreenProps<T> {
  title: string;
  /** What useTruth returned. */
  source: Wrong & {
    truth: T | null;
    clearActionError: () => void;
    refresh: () => Promise<void>;
  };
  sheetOpen?: boolean;
  children: (truth: T) => ReactNode;
}

/** The banner in an open sheet: why its action was refused, or that the view behind it is old. */
export function sheetBanner({ names, loadError, actionError }: Wrong): ReactNode {
  const error = actionError ?? loadError;
  return error && <ErrorBanner error={error} names={names} />;
}

export function Screen<T>({ title, source, sheetOpen = false, children }: ScreenProps<T>) {
  const { truth, names, loadError, actionError, clearActionError, refresh } = source;
  // One cut network stops the tap and the fetch after it. That is one message.
  const sameCause = loadError !== null && actionError?.kind === 'network';
  return (
    <section className="screen">
      <h1 className="screen-title">{title}</h1>
      {!sheetOpen && (
        <div className="banners">
          {actionError !== null && !sameCause && (
            <ErrorBanner
              about={t('error.action')}
              error={actionError}
              names={names}
              onDismiss={clearActionError}
            />
          )}
          {loadError !== null && <ErrorBanner error={loadError} onRetry={() => void refresh()} />}
        </div>
      )}
      {truth !== null
        ? children(truth)
        : loadError === null && <p className="screen-placeholder">{t('common.loading')}</p>}
    </section>
  );
}
