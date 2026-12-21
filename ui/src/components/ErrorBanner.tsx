/*
 * ErrorBanner — the honest-failure surface (plan Task 3: red, specific
 * message, failures[] listed). Renders ONLY from a classified ApiError;
 * there is no generic "something went wrong" path that could hide detail.
 */

import { ApiError } from '../api';
import { t } from '../i18n';

export interface ErrorBannerProps {
  error: ApiError;
  onDismiss?: (() => void) | undefined;
  onRetry?: (() => void) | undefined;
}

export function ErrorBanner({ error, onDismiss, onRetry }: ErrorBannerProps) {
  return (
    <div className="error-banner" role="alert">
      <p className="error-banner-headline">{t(`error.${error.kind}`)}</p>
      {/* The engine's own message — specific, never swallowed. */}
      <p className="error-banner-detail">{error.message}</p>
      {error.failures.length > 0 && (
        <div className="error-banner-failures">
          <p className="error-banner-failures-title">
            {t('error.failuresTitle', { count: error.failures.length })}
          </p>
          <ul>
            {error.failures.map((f, i) => (
              <li key={`${f.mac ?? f.target ?? 'leg'}-${i}`}>
                <code>{f.mac ?? f.target ?? '?'}</code>
                {f.error ? ` — ${f.error}` : null}
              </li>
            ))}
          </ul>
        </div>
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
