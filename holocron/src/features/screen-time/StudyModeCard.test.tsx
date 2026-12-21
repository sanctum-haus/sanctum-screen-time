// Test scope: render + happy-path mutation for StudyModeCard.
// Runs under vitest + @testing-library/react when wired into the host app's
// test config. The fragment directory has no standalone vitest runner —
// these files travel with the components and execute in the host pipeline.

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { StudyModeCard } from './StudyModeCard'
import { ToastProvider } from './_ui/toast'
import type { ScreenChild, ScreenStatus } from './screen-time.api'

vi.mock('./screen-time.api', async () => {
  const actual = await vi.importActual<typeof import('./screen-time.api')>('./screen-time.api')
  return {
    ...actual,
    setStudyMode: vi.fn(async () => ({
      ok: true,
      applied_to: ['vrvana_pc', 'nintendo_switch_1'],
      snapshot_path: '/tmp/devices.yaml.snap-2026-05-25T01-00-00Z.bak',
    })),
  }
})

import { setStudyMode } from './screen-time.api'

function mkChild(overrides: Partial<ScreenChild> = {}): ScreenChild {
  return {
    name: 'jordan',
    curfew: '21:30',
    wake: '07:00',
    schedule_type: 'weekday',
    curfew_active: false,
    phone_on_wifi: true,
    considered_awake: true,
    minutes_until_curfew: 90,
    ...overrides,
  }
}

function mkStatus(): ScreenStatus {
  return {
    children: [mkChild()],
    shared_devices: ['ps5_fe3a2a'],
    shared_blocked: false,
    screens: [
      { key: 'vrvana_pc', name: 'VRVANA Basement PC', curfew: '21:30', blocked: false, device_count: 1 },
      { key: 'nintendo_switch_1', name: 'Nintendo Switch 1', curfew: '21:30', blocked: false, device_count: 1 },
      { key: 'nintendo_switch_2', name: 'Nintendo Switch 2', curfew: '21:30', blocked: false, device_count: 0 },
      { key: 'steam_deck', name: 'Steam Deck', curfew: '21:30', blocked: false, device_count: 0 },
      { key: 'basement_appletv', name: 'Basement Apple TV', curfew: '22:00', blocked: false, device_count: 2 },
      { key: 'first_floor_appletv', name: 'First Floor Apple TV', curfew: '22:00', blocked: false, device_count: 3 },
    ],
  }
}

function renderCard(props: Partial<Parameters<typeof StudyModeCard>[0]> = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  const status = props.status ?? mkStatus()
  const child = props.child ?? status.children[0]
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <StudyModeCard child={child} status={status} initial={props.initial} />
      </ToastProvider>
    </QueryClientProvider>,
  )
}

describe('StudyModeCard', () => {
  beforeEach(() => {
    vi.mocked(setStudyMode).mockClear()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('renders title, child name, and the affected screens preview', () => {
    renderCard()
    expect(screen.getByRole('heading', { name: /study mode/i })).toBeInTheDocument()
    expect(screen.getByText(/jordan/i)).toBeInTheDocument()
    // All 6 default targets should appear since mkStatus includes all of them.
    expect(screen.getByText('VRVANA Basement PC')).toBeInTheDocument()
    expect(screen.getByText('Nintendo Switch 2')).toBeInTheDocument()
    expect(screen.getByText('Steam Deck')).toBeInTheDocument()
  })

  it('warns the operator about screens with no MACs attached', () => {
    renderCard()
    // Two chips ("· no MACs") + one summary banner ("Nintendo Switch 2, Steam Deck …")
    const chipBadges = screen.getAllByText(/no MACs/i)
    expect(chipBadges.length).toBeGreaterThanOrEqual(2)
    expect(screen.getByText(/Nintendo Switch 2, Steam Deck/)).toBeInTheDocument()
  })

  it('calls setStudyMode with the form values on Apply', async () => {
    const user = userEvent.setup()
    renderCard()

    // Set curfew + wake + until via the labeled inputs. jsdom's
    // type=time / type=date inputs accept fireEvent.change reliably;
    // userEvent.type can be flaky on these picker-bound types.
    const curfew = screen.getByLabelText(/^curfew$/i)
    const wake = screen.getByLabelText(/^wake$/i)
    const until = screen.getByLabelText(/^until$/i)

    fireEvent.change(curfew, { target: { value: '20:00' } })
    fireEvent.change(wake, { target: { value: '07:00' } })
    fireEvent.change(until, { target: { value: '2027-01-01' } })

    await user.click(screen.getByTestId('study-mode-apply-jordan'))

    await waitFor(() => {
      expect(vi.mocked(setStudyMode)).toHaveBeenCalledTimes(1)
    })
    const call = vi.mocked(setStudyMode).mock.calls[0]![0] as {
      data: { child: string; body: Record<string, unknown> }
    }
    expect(call.data.child).toBe('jordan')
    expect(call.data.body.curfew).toBe('20:00')
    expect(call.data.body.wake).toBe('07:00')
    expect(call.data.body.until).toBe('2027-01-01')
    expect(call.data.body.screens).toEqual(
      expect.arrayContaining(['vrvana_pc', 'nintendo_switch_1', 'steam_deck']),
    )
  })

  it('the on/off switch fires a mutation immediately (no Apply press required)', async () => {
    const user = userEvent.setup()
    renderCard()
    await user.click(screen.getByRole('switch', { name: /study mode for jordan/i }))
    await waitFor(() => expect(vi.mocked(setStudyMode)).toHaveBeenCalled())
    const call = vi.mocked(setStudyMode).mock.calls[0]![0] as {
      data: { body: { enabled?: boolean } }
    }
    expect(call.data.body.enabled).toBe(true)
  })
})
