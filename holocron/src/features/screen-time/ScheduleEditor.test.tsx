import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ScheduleEditor } from './ScheduleEditor'
import { ToastProvider } from './_ui/toast'

vi.mock('./screen-time.api', async () => {
  const actual = await vi.importActual<typeof import('./screen-time.api')>('./screen-time.api')
  return {
    ...actual,
    getScreenSchedule: vi.fn(async () => ({
      child: 'jordan',
      weekday: { curfew: '21:30', wake: '07:00' },
      weekend: { curfew: '23:00', wake: '09:00' },
      holiday: { curfew: '23:00', wake: '09:00' },
      effective: { curfew: '21:30', wake: '07:00', schedule_type: 'weekday' },
    })),
    setSchedule: vi.fn(async () => ({
      ok: true,
      target: 'jordan',
      layer: 'weekday',
      before: { curfew: '21:30', wake: '07:00' },
      after: { curfew: '21:00', wake: '07:00' },
      snapshot_path: '/tmp/devices.yaml.snap-2026-05-25T01-05-00Z.bak',
    })),
  }
})

import { setSchedule } from './screen-time.api'

function renderEditor() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <ScheduleEditor target="jordan" open onClose={() => {}} />
      </ToastProvider>
    </QueryClientProvider>,
  )
}

describe('ScheduleEditor', () => {
  beforeEach(() => {
    vi.mocked(setSchedule).mockClear()
  })

  it('renders all four layers (Weekday/Weekend/Holiday/Study Mode)', async () => {
    renderEditor()
    expect(await screen.findByRole('heading', { name: /weekday/i })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /weekend/i })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /holiday/i })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /study mode/i })).toBeInTheDocument()
  })

  it('Apply Weekday calls setSchedule with the edited times', async () => {
    const user = userEvent.setup()
    renderEditor()
    // Wait for the schedule to load (Weekday section appears).
    await screen.findByRole('heading', { name: /weekday/i })

    // The Apply button is disabled until the form is dirty.
    const applyBtn = screen.getByTestId('schedule-apply-jordan-weekday')
    expect(applyBtn).toBeDisabled()

    // Edit weekday curfew. Many "Curfew" labels exist (one per layer); pick
    // the input by id which is deterministic. fireEvent.change is the
    // jsdom-safe way to set type=time values.
    const weekdayCurfew = document.getElementById('jordan-weekday-curfew') as HTMLInputElement
    expect(weekdayCurfew).not.toBeNull()
    fireEvent.change(weekdayCurfew, { target: { value: '21:00' } })

    await waitFor(() => expect(applyBtn).not.toBeDisabled())
    await user.click(applyBtn)

    await waitFor(() => expect(vi.mocked(setSchedule)).toHaveBeenCalledTimes(1))
    const call = vi.mocked(setSchedule).mock.calls[0]![0] as {
      data: { target: string; body: { layer: string; curfew: string; wake: string } }
    }
    expect(call.data.target).toBe('jordan')
    expect(call.data.body.layer).toBe('weekday')
    expect(call.data.body.curfew).toBe('21:00')
    expect(call.data.body.wake).toBe('07:00')
  })
})
