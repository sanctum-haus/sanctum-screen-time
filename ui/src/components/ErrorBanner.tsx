/*
 * ErrorBanner — the honest-failure surface (red, specific
 * message, failures[] listed). Renders ONLY from a classified ApiError;
 * there is no generic "something went wrong" path that could hide detail.
 */

import { ApiError } from '../api';
import { t } from '../i18n';
import type { Names } from '../names';
import type { Failure } from '../types';

export interface ErrorBannerProps {
  error: ApiError;
  /** What it is about, when that is no longer on the screen. */
  about?: string | undefined;
  /** The home's names, so that a failure names the TV and not only its code. */
  names?: Names | undefined;
  onDismiss?: (() => void) | undefined;
  onRetry?: (() => void) | undefined;
}

/** «Télé du salon · 02:00:00:00:00:03 · block_failed» */
export function failureLine(failure: Failure, names?: Names): string {
  const { target, mac, error } = failure;
  const name = names?.get(target ?? '') ?? names?.get(mac ?? '') ?? target;
  return [name, mac, error].filter(Boolean).join(' · ') || '?';
}

export function ErrorBanner({ error, about, names, onDismiss, onRetry }: ErrorBannerProps) {
  return (
    <div className="error-banner" role="alert">
      {about !== undefined && <p className="error-banner-about">{about}</p>}
      <p className="error-banner-headline">{t(`error.${error.kind}`)}</p>
      {error.failures.length > 0 ? (
        <div className="error-banner-failures">
          <p className="error-banner-failures-title">
            {t('error.failuresTitle', { count: error.failures.length })}
          </p>
          <ul>
            {error.failures.map((failure, i) => (
              <li key={`${failure.mac ?? failure.target ?? ''}-${i}`}>{failureLine(failure, names)}</li>
            ))}
          </ul>
        </div>
      ) : (
        /* The engine's own message — specific, never swallowed. */
        <p className="error-banner-detail">{error.message}</p>
      )}
      {(onRetry || onDismiss) && (
        <div className="error-banner-actions">
          {onRetry && (
            <button type="button" className="error-banner-btn" onClick={onRetry}>
              {t('common.retry')}
            </button>
          )}
          {onDismiss && (
            <button type="button" className="error-banner-btn" onClick={onDismiss}>
              {t('common.close')}
            </button>
          )}
        </div>
      )}
    </div>
  );
}
