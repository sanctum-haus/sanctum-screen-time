import { useState } from 'react'
import { ScheduleCard } from './ScheduleCard'
import { ScheduleEditor } from './ScheduleEditor'
import { Button } from './_ui/controls'

interface Props {
  target: string
}

// Pure layering: keeps the existing read-only `ScheduleCard` exactly as-is
// and adds an "Edit schedule" affordance that opens the drawer-based
// `ScheduleEditor`. The button sits above the card on small screens and
// floats to the right on >=sm, which keeps the read-only layout unchanged.
export function ScheduleCardWithEdit({ target }: Props) {
  const [open, setOpen] = useState(false)
  return (
    <div className="relative group">
      <ScheduleCard />
      <div className="pointer-events-none absolute right-3 top-3 opacity-0 transition group-hover:opacity-100 focus-within:opacity-100 sm:opacity-60">
        <Button
          tone="secondary"
          className="pointer-events-auto"
          onClick={() => setOpen(true)}
          data-testid={`schedule-edit-open-${target}`}
        >
          Edit schedule
        </Button>
      </div>
      <ScheduleEditor target={target} open={open} onClose={() => setOpen(false)} />
    </div>
  )
}
