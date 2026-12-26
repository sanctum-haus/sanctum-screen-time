/*
 * BudgetBar: daily screen budget for one kid (only if a budget
 * is configured). Fill color is STATUS, never decoration: accent while
 * healthy, --warn past warn_at_pct, --bad when exhausted.
 *
 * A budget that is not armed counts and stops nothing, and the bar says so.
 */

import type { Budget } from '../types';
import { t } from '../i18n';
import { formatDuration } from '../time';

export type BudgetTone = 'ok' | 'warn' | 'bad';

export function budgetTone(budget: Budget): BudgetTone {
  if (budget.remaining_minutes <= 0) return 'bad';
  const usedPct = (budget.used_minutes / budget.daily_minutes) * 100;
  return usedPct >= budget.warn_at_pct ? 'warn' : 'ok';
}

/** «Il reste 36 min aujourd'hui · compté, pas appliqué» */
export function budgetLine(budget: Budget): string {
  const left =
    budget.remaining_minutes <= 0
      ? t('kid.budget.exhausted')
      : t('kid.budget.remaining', { duration: formatDuration(budget.remaining_minutes) });
  return budget.armed ? left : `${left} · ${t('kid.budget.countedOnly')}`;
}

export function BudgetBar({ budget }: { budget: Budget }) {
  const pct = Math.min(100, Math.max(0, (budget.used_minutes / budget.daily_minutes) * 100));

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
        <div className={`budget-fill budget-${budgetTone(budget)}`} style={{ width: `${pct}%` }} />
      </div>
      <p className="budget-label">{budgetLine(budget)}</p>
    </div>
  );
}
