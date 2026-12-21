import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
  CartesianGrid,
} from 'recharts'
import { useQuery } from '@tanstack/react-query'
import { screenReportQuery } from './screen-time.queries'
import { format } from 'date-fns'

export function EnforcementChart() {
  const { data: report, isLoading } = useQuery(screenReportQuery)

  if (isLoading) {
    return (
      <div className="h-80 animate-pulse rounded-xl border border-gray-800 bg-gray-900/50" />
    )
  }

  if (!report || report.length === 0) {
    return (
      <div className="rounded-xl border border-gray-800 bg-gray-900/50 p-4">
        <h3 className="text-sm font-semibold text-gray-300">Enforcement History</h3>
        <div className="flex h-32 items-center justify-center">
          <p className="text-sm text-gray-500">No enforcement data available</p>
        </div>
      </div>
    )
  }

  const chartData = report.map((d) => ({
    ...d,
    dateLabel: format(new Date(d.date), 'MMM d'),
  }))

  return (
    <div className="rounded-xl border border-gray-800 bg-gray-900/50 p-4">
      <h3 className="text-sm font-semibold text-gray-300">Enforcement History</h3>
      <p className="mt-1 text-xs text-gray-500">
        Daily blocks and overrides over the past 30 days
      </p>

      <div className="mt-4 h-64">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={chartData}>
            <CartesianGrid strokeDasharray="3 3" stroke="var(--color-gray-800)" />
            <XAxis
              dataKey="dateLabel"
              tick={{ fill: 'var(--color-gray-500)', fontSize: 10 }}
              tickLine={false}
            />
            <YAxis
              tick={{ fill: 'var(--color-gray-500)', fontSize: 10 }}
              tickLine={false}
              axisLine={false}
              allowDecimals={false}
            />
            <Tooltip
              contentStyle={{
                backgroundColor: 'var(--color-gray-900)',
                border: '1px solid var(--color-gray-700)',
                borderRadius: '8px',
                fontSize: '12px',
              }}
            />
            <Bar
              dataKey="blocks"
              name="Blocks"
              fill="#f87171"
              radius={[2, 2, 0, 0]}
            />
            <Bar
              dataKey="overrides"
              name="Overrides"
              fill="#fbbf24"
              radius={[2, 2, 0, 0]}
            />
          </BarChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}
