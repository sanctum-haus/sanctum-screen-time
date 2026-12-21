/*
 * BudgetBar — daily screen budget for one kid (plan Task 3: budget bar
 * if configured). Fill color is STATUS, never decoration: accent while
 * healthy, --warn past warn_at_pct, --bad when exhausted.
 */

import type { Budget } from '../types';
import { t } from '../i18n';
import { formatDuration } from '../time';

export type BudgetTone = 'ok' | 'warn' | 'bad';

export function budgetTone(budget: Budget): BudgetTone {
  if (budget.remaining_minutes <= 0) return 'bad';
  const usedPct = (budget.used_minutes / budget.daily_minutes) * 100;
  if (budget.warn_at_pct !== null && usedPct >= budget.warn_at_pct) return 'warn';
  return 'ok';
}

export function BudgetBar({ budget }: { budget: Budget }) {
  const tone = budgetTone(budget);
  const pct = Math.min(100, Math.max(0, (budget.used_minutes / budget.daily_minutes) * 100));
  const label =
    budget.remaining_minutes <= 0
      ? t('kid.budget.exhausted')
      : t('kid.budget.remaining', { duration: formatDuration(budget.remaining_minutes) });

  return (
    <div className="budget">
      <div
        className="budget-track"
        role="progressbar"
        aria-label={t('kid.budget.label')}
        aria-valuemin={0}
        aria-valuemax={budget.daily_minutes}
        aria-valuenow={Math.min(budget.used_minutes, budget.daily_minutes)}
      >
        <div className={`budget-fill budget-${tone}`} style={{ width: `${pct}%` }} />
      </div>
      <p className="budget-label">{label}</p>
    </div>
  );
}
