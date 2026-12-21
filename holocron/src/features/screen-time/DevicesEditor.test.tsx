import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { DevicesEditor } from './DevicesEditor'
import { ToastProvider } from './_ui/toast'

vi.mock('./screen-time.api', async () => {
  const actual = await vi.importActual<typeof import('./screen-time.api')>('./screen-time.api')
  return {
    ...actual,
    getScreenStatus: vi.fn(async () => ({
      children: [],
      shared_devices: [],
      shared_blocked: false,
      screens: [
        { key: 'vrvana_pc', name: 'VRVANA Basement PC', curfew: '21:30', blocked: false, device_count: 1 },
        { key: 'nintendo_switch_2', name: 'Nintendo Switch 2', curfew: '21:30', blocked: false, device_count: 0 },
      ],
    })),
    updateScreenMacs: vi.fn(async () => ({
      ok: true,
      screen: 'nintendo_switch_2',
      before: [],
      after: ['7C:BB:8A:00:0A:10'],
      snapshot_path: '/tmp/devices.yaml.snap-2026-05-25T01-10-00Z.bak',
    })),
  }
})

import { updateScreenMacs } from './screen-time.api'

function renderEditor(macsByScreen?: Record<string, string[]>) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <DevicesEditor macsByScreen={macsByScreen} />
      </ToastProvider>
    </QueryClientProvider>,
  )
}

describe('DevicesEditor', () => {
  beforeEach(() => {
    vi.mocked(updateScreenMacs).mockClear()
  })

  it('lists every screen and pre-opens screens with zero MACs', async () => {
    renderEditor()
    expect(await screen.findByText('VRVANA Basement PC')).toBeInTheDocument()
    expect(screen.getByText('Nintendo Switch 2')).toBeInTheDocument()
    // The empty screen should be expanded → "+ Add MAC" form visible.
    expect(screen.getByTestId('add-mac-form-nintendo_switch_2')).toBeInTheDocument()
    // The non-empty screen stays collapsed.
    expect(screen.queryByTestId('add-mac-form-vrvana_pc')).not.toBeInTheDocument()
  })

  it('adds a MAC via the form and normalizes the input', async () => {
    const user = userEvent.setup()
    renderEditor()
    await screen.findByText('Nintendo Switch 2')

    const input = document.getElementById('add-mac-nintendo_switch_2') as HTMLInputElement
    expect(input).not.toBeNull()
    // Paste a no-separator MAC; submit. The form should normalize to colon form.
    await user.clear(input)
    await user.type(input, '7cbb8a112233')
    await user.click(screen.getByTestId('add-mac-submit-nintendo_switch_2'))

    await waitFor(() => expect(vi.mocked(updateScreenMacs)).toHaveBeenCalledTimes(1))
    const call = vi.mocked(updateScreenMacs).mock.calls[0]![0] as {
      data: { screen: string; body: { add: string[] } }
    }
    expect(call.data.screen).toBe('nintendo_switch_2')
    expect(call.data.body).toEqual({ add: ['7C:BB:8A:00:0A:10'] })
  })

  it('rejects an invalid MAC on submit and never calls the API', async () => {
    const user = userEvent.setup()
    renderEditor()
    await screen.findByText('Nintendo Switch 2')

    const input = document.getElementById('add-mac-nintendo_switch_2') as HTMLInputElement
    expect(input).not.toBeNull()
    await user.clear(input)
    await user.type(input, 'not-a-mac')
    await user.click(screen.getByTestId('add-mac-submit-nintendo_switch_2'))

    expect(await screen.findByRole('alert')).toHaveTextContent(/12 hex characters/i)
    expect(vi.mocked(updateScreenMacs)).not.toHaveBeenCalled()
  })
})
