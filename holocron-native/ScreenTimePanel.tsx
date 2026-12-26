import React, { useState, useEffect } from 'react'
import { motion, AnimatePresence } from 'framer-motion'

// ── Types ────────────────────────────────────────────────────
interface ChildStatus {
  name: string
  curfew: string | null   // null: no curfew comes before noon of tomorrow
  wake: string | null
  schedule_type: string
  curfew_active: boolean
  phone_on_wifi: boolean
  considered_awake: boolean
  minutes_until_curfew: number
  override_until: string | null
}

interface ScreenStatus {
  key: string
  name: string
  curfew: string | null
  schedule_type: string
  blocked: boolean
  minutes_until_curfew: number
  device_count: number
}

interface StatusData {
  timestamp: string
  children: ChildStatus[]
  shared_devices: any[]
  shared_blocked: boolean
  screens: ScreenStatus[]
}

interface DigestData {
  nights_enforced: number
  total_blocks: number
  overrides_used: number
  credits_earned: number
}

interface CreditsData {
  balance: number
  credits: any[]
}

interface ScheduleData {
  is_weekend_night: boolean
  is_holiday: boolean
  holiday_name: string | null
  schedules: Record<string, {
    effective_curfew: string | null
    effective_wake: string | null
    schedule_type: string
    weekday: { curfew: string; wake: string }
    weekend: { curfew: string; wake: string }
    holiday: { curfew: string; wake: string }
  }>
}

// ── Helpers ──────────────────────────────────────────────────
const FF = 'http://127.0.0.1:4077'

async function ffGet(path: string) {
  const res = await fetch(`${FF}${path}`, { cache: 'no-store' })
  if (!res.ok) throw new Error(`${res.status}`)
  return res.json()
}

async function ffPost(path: string, body: any) {
  const res = await fetch(`${FF}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  // Mirror ffGet: a POST that 401s/502s used to resolve as a "successful"
  // object, so doAction() showed the green feedback over a real failure. Throw
  // an annotated error so the caller can render an honest, specific message.
  // The server contract returns 502 + failures[] on partial enforcement (and
  // can return failures[] on a 200), so check both.
  let parsed: any = {}
  try { parsed = await res.json() } catch { /* empty/non-JSON body */ }
  const failures = Array.isArray(parsed?.failures) ? parsed.failures : []
  if (!res.ok || failures.length) {
    const err: any = new Error(`ffPost ${path} ${res.status}`)
    err.status = res.status
    err.failures = failures
    err.kind = res.status === 401 || res.status === 403 ? 'auth'
      : res.status === 502 || failures.length ? 'partial'
      : res.ok ? 'partial' : 'server'
    throw err
  }
  return parsed
}

// Map a thrown ffPost error to a specific operator-legible message instead of a
// flat "Erreur" — distinguishes auth / partial-enforcement / server failures.
function ffErrMessage(e: any): string {
  if (e?.kind === 'auth') return 'Non autorisé — jeton requis'
  if (e?.kind === 'partial') {
    const n = e?.failures?.length || 0
    // A 200: the wish counts, and the engine asks the late device again.
    if (e?.status === 200) return `C'est fait, mais ${n} appareil(s) en retard`
    return n ? `${n} appareil(s) n'ont pas obéi` : 'Blocage partiel'
  }
  if (e?.kind === 'server') return 'Le contrôleur a refusé'
  return 'Erreur'
}

function formatCountdown(mins: number): string {
  if (mins <= 0) return '0:00'
  const h = Math.floor(mins / 60)
  const m = Math.round(mins % 60)
  return h > 0 ? `${h}h${m.toString().padStart(2, '0')}` : `${m}m`
}

// ── Sub-components ───────────────────────────────────────────

function StatCard({ label, value, color }: { label: string; value: string | number; color: string }) {
  return (
    <div className="card" style={{ padding: '20px 24px', textAlign: 'center' }}>
      <div style={{ fontSize: '0.55rem', letterSpacing: '0.3em', opacity: 0.4, marginBottom: 8, textTransform: 'uppercase' }}>{label}</div>
      <div style={{ fontSize: '1.6rem', fontWeight: 100, color, fontVariantNumeric: 'tabular-nums' }}>{value}</div>
    </div>
  )
}

function CurfewRing({ child }: { child: ChildStatus }) {
  const isActive = child.curfew_active
  const mins = child.minutes_until_curfew
  // Ring progress: 0 at curfew, 1 when far away. Max 360 min (6 hours) for full ring.
  const pct = isActive ? 0 : child.curfew ? Math.min(mins / 360, 1) : 1
  const r = 54
  const circ = 2 * Math.PI * r
  const offset = circ * (1 - pct)
  const color = isActive ? 'var(--ring-red, #ff3b30)' : !child.curfew ? 'var(--primary)' : mins < 30 ? '#ff9500' : mins < 60 ? '#ffcc00' : 'var(--primary)'

  return (
    <div style={{ position: 'relative', width: 140, height: 140 }}>
      <svg viewBox="0 0 130 130" style={{ width: '100%', height: '100%' }}>
        <circle cx="65" cy="65" r={r} fill="none" stroke="rgba(255,255,255,0.06)" strokeWidth="4" />
        <motion.circle
          cx="65" cy="65" r={r} fill="none" stroke={color} strokeWidth="4"
          strokeDasharray={circ} strokeDashoffset={offset}
          strokeLinecap="round"
          style={{ transform: 'rotate(-90deg)', transformOrigin: '65px 65px' }}
          animate={{ strokeDashoffset: offset }}
          transition={{ duration: 1.5, ease: [0.16, 1, 0.3, 1] }}
        />
      </svg>
      <div style={{ position: 'absolute', inset: 0, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center' }}>
        {isActive ? (
          <>
            <div style={{ fontSize: '1.4rem', fontWeight: 100, color }}>DODO</div>
            <div style={{ fontSize: '0.55rem', letterSpacing: '0.2em', opacity: 0.4, marginTop: 4 }}>COUVRE-FEU ACTIF</div>
          </>
        ) : !child.curfew ? (
          <div style={{ fontSize: '0.55rem', letterSpacing: '0.2em', opacity: 0.4 }}>PAS DE COUVRE-FEU</div>
        ) : (
          <>
            <div style={{ fontSize: '1.6rem', fontWeight: 100, color, fontVariantNumeric: 'tabular-nums' }}>{formatCountdown(mins)}</div>
            <div style={{ fontSize: '0.55rem', letterSpacing: '0.2em', opacity: 0.4, marginTop: 4 }}>AVANT {child.curfew}</div>
          </>
        )}
      </div>
    </div>
  )
}

function PhoneStatus({ child }: { child: ChildStatus }) {
  const isOn = child.phone_on_wifi
  const awake = child.considered_awake
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 8 }}>
      <motion.div
        animate={{ scale: isOn ? [1, 1.3, 1] : 1, opacity: isOn ? 1 : 0.3 }}
        transition={{ duration: 2, repeat: isOn ? Infinity : 0 }}
        style={{ width: 8, height: 8, borderRadius: '50%', background: isOn ? '#34c759' : '#666' }}
      />
      <span style={{ fontSize: '0.7rem', letterSpacing: '0.15em', opacity: 0.5 }}>
        TÉL {isOn ? 'EN LIGNE' : 'HORS LIGNE'} · {awake ? 'ÉVEILLÉ' : 'ENDORMI'}
      </span>
    </div>
  )
}

function ScreenRow({ screen }: { screen: ScreenStatus }) {
  return (
    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '12px 0', borderBottom: '0.5px solid rgba(255,255,255,0.05)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        <div style={{ width: 6, height: 6, borderRadius: '50%', background: screen.blocked ? '#ff3b30' : '#34c759', boxShadow: screen.blocked ? '0 0 8px #ff3b3066' : '0 0 8px #34c75966' }} />
        <div>
          <div style={{ fontSize: '0.8rem', fontWeight: 200 }}>{screen.name}</div>
          <div style={{ fontSize: '0.6rem', opacity: 0.3 }}>{screen.device_count} device{screen.device_count !== 1 ? 's' : ''} · {screen.schedule_type}</div>
        </div>
      </div>
      <div style={{ fontSize: '0.7rem', fontVariantNumeric: 'tabular-nums' }}>
        {screen.blocked ? (
          <span style={{ color: '#ff3b30', fontWeight: 300 }}>BLOQUÉ</span>
        ) : (
          <span style={{ opacity: 0.4 }}>{screen.curfew ? `${screen.curfew} · ${formatCountdown(screen.minutes_until_curfew)}` : '—'}</span>
        )}
      </div>
    </div>
  )
}

function QuickAction({ label, icon, color, onClick }: { label: string; icon: string; color: string; onClick: () => void }) {
  return (
    <motion.button
      whileHover={{ scale: 1.04, backgroundColor: `${color}22` }}
      whileTap={{ scale: 0.96 }}
      onClick={onClick}
      style={{
        display: 'flex', alignItems: 'center', gap: 8,
        padding: '10px 16px', borderRadius: 12,
        background: `${color}11`, border: `0.5px solid ${color}33`,
        color, fontSize: '0.75rem', fontWeight: 300, letterSpacing: '0.1em',
        cursor: 'pointer', transition: 'all 0.2s',
      }}
    >
      <span>{icon}</span> {label}
    </motion.button>
  )
}

function ScheduleBlock({ label, curfew, wake, active }: { label: string; curfew: string; wake: string; active: boolean }) {
  return (
    <div style={{
      padding: '14px 18px', borderRadius: 14,
      background: active ? 'rgba(var(--primary-rgb), 0.08)' : 'rgba(255,255,255,0.02)',
      border: active ? '0.5px solid rgba(var(--primary-rgb), 0.3)' : '0.5px solid rgba(255,255,255,0.05)',
      flex: 1,
    }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 8 }}>
        <div style={{ fontSize: '0.55rem', letterSpacing: '0.2em', textTransform: 'uppercase', opacity: active ? 0.8 : 0.35 }}>{label}</div>
        {active && <div style={{ fontSize: '0.45rem', padding: '2px 6px', borderRadius: 999, background: 'rgba(var(--primary-rgb), 0.2)', color: 'var(--primary)' }}>ACTIF</div>}
      </div>
      <div style={{ fontSize: '0.9rem', fontWeight: 100, fontVariantNumeric: 'tabular-nums', opacity: active ? 1 : 0.4 }}>
        {curfew} → {wake}
      </div>
    </div>
  )
}

// ── Main Panel ───────────────────────────────────────────────

export function ScreenTimePanel() {
  const [status, setStatus] = useState<StatusData | null>(null)
  const [digest, setDigest] = useState<DigestData | null>(null)
  const [credits, setCredits] = useState<CreditsData | null>(null)
  const [schedule, setSchedule] = useState<ScheduleData | null>(null)
  const [actionFeedback, setActionFeedback] = useState('')
  const [connected, setConnected] = useState(true)

  const poll = async () => {
    try {
      const [s, d, c, sc] = await Promise.all([
        ffGet('/screen/status'),
        ffGet('/screen/digest?days=7'),
        ffGet('/screen/credits?target=jordan'),
        ffGet('/screen/schedule?child=jordan'),
      ])
      setStatus(s); setDigest(d); setCredits(c); setSchedule(sc)
      setConnected(true)
    } catch {
      setConnected(false)
    }
  }

  useEffect(() => {
    poll()
    const iv = setInterval(poll, 10000)
    return () => clearInterval(iv)
  }, [])

  const doAction = async (label: string, fn: () => Promise<any>) => {
    try {
      await fn()
      setActionFeedback(label)
      setTimeout(() => setActionFeedback(''), 2000)
      poll()
    } catch (e) {
      // Honest feedback: render the specific failure cause, not a blanket
      // "Erreur" that hides a 502 partial-enforcement behind a 401 behind a
      // server refusal.
      setActionFeedback(ffErrMessage(e))
      setTimeout(() => setActionFeedback(''), 2500)
    }
  }

  if (!connected || !status) {
    return (
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '60vh', opacity: 0.3 }}>
        <div style={{ textAlign: 'center' }}>
          <div style={{ fontSize: '2rem', marginBottom: 16 }}>🛡️</div>
          <div style={{ fontSize: '0.7rem', letterSpacing: '0.3em' }}>FORCE FLOW OFFLINE</div>
          <div style={{ fontSize: '0.55rem', opacity: 0.5, marginTop: 8 }}>Waiting for port 4077...</div>
        </div>
      </div>
    )
  }

  const child = status.children[0] // Jordan
  const sched = schedule?.schedules?.jordan

  return (
    <motion.div
      initial={{ opacity: 0, scale: 0.98 }}
      animate={{ opacity: 1, scale: 1 }}
      exit={{ opacity: 0 }}
      style={{ display: 'flex', flexDirection: 'column', gap: 24, paddingBottom: 24 }}
    >
      {/* ── Action Feedback Toast ── */}
      <AnimatePresence>
        {actionFeedback && (
          <motion.div
            initial={{ opacity: 0, y: -20 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -20 }}
            style={{
              position: 'fixed', top: 60, left: '50%', transform: 'translateX(-50%)',
              padding: '8px 24px', borderRadius: 999,
              background: 'rgba(var(--primary-rgb), 0.2)', border: '0.5px solid rgba(var(--primary-rgb), 0.3)',
              color: 'var(--primary)', fontSize: '0.7rem', letterSpacing: '0.15em', zIndex: 100,
            }}
          >
            {actionFeedback}
          </motion.div>
        )}
      </AnimatePresence>

      {/* ── Weekly Digest Stats ── */}
      {digest && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 16 }}>
          <StatCard label="Nuits appliquées" value={`${digest.nights_enforced}/7`} color="#3b82f6" />
          <StatCard label="Blocages" value={digest.total_blocks} color="#ef4444" />
          <StatCard label="Dérogations" value={digest.overrides_used} color="#f59e0b" />
          <StatCard label="Crédit dispo" value={`${credits?.balance || 0}m`} color="#10b981" />
        </div>
      )}

      {/* ── Child Status + Ring ── */}
      {child && (
        <div className="card" style={{ padding: 28 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 32 }}>
            <CurfewRing child={child} />
            <div style={{ flex: 1 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 4 }}>
                <div style={{ fontSize: '1.2rem', fontWeight: 200, letterSpacing: '0.15em' }}>{child.name.toUpperCase()}</div>
                <div style={{
                  fontSize: '0.5rem', padding: '3px 8px', borderRadius: 999, letterSpacing: '0.15em',
                  background: child.schedule_type === 'weekend' ? 'rgba(168,85,247,0.15)' : child.schedule_type === 'holiday' ? 'rgba(59,130,246,0.15)' : 'rgba(255,255,255,0.05)',
                  color: child.schedule_type === 'weekend' ? '#a855f7' : child.schedule_type === 'holiday' ? '#3b82f6' : 'rgba(255,255,255,0.4)',
                }}>
                  {child.schedule_type === 'weekend' ? 'FIN DE SEMAINE' : child.schedule_type === 'holiday' ? 'CONGÉ' : 'SEMAINE'}
                </div>
              </div>
              <PhoneStatus child={child} />
              {child.override_until && (
                <div style={{ fontSize: '0.6rem', color: '#f59e0b', marginTop: 6, opacity: 0.7 }}>
                  DÉROGATION JUSQU'À {new Date(child.override_until).toLocaleTimeString('fr-CA', { hour: '2-digit', minute: '2-digit' })}
                </div>
              )}

              {/* Quick Actions */}
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 16 }}>
                <QuickAction label="+15 MIN" icon="⏱" color="#f59e0b" onClick={() => doAction('+15 min accordé', () => ffPost('/screen/override', { target: 'shared', minutes: 15 }))} />
                <QuickAction label="+30 MIN" icon="⏱" color="#f59e0b" onClick={() => doAction('+30 min accordé', () => ffPost('/screen/override', { target: 'shared', minutes: 30 }))} />
                <QuickAction label="DODO" icon="🌙" color="#ff3b30" onClick={() => doAction('Dodo activé', () => ffPost('/screen/block', { target: 'shared' }))} />
                <QuickAction label="DEVOIRS" icon="📚" color="#5856D6" onClick={() => doAction('Mode devoirs', () => ffPost('/screen/homework', { target: 'jordan', action: 'start', minutes: 120 }))} />
                <QuickAction label="CRÉDIT +15" icon="⭐" color="#34c759" onClick={() => doAction('+15 min crédit', () => ffPost('/screen/credit', { target: 'jordan', reason: 'Bon comportement', minutes: 15, granted_by: 'parent' }))} />
              </div>
            </div>
          </div>
        </div>
      )}

      {/* ── Schedule ── */}
      {sched && (
        <div className="card" style={{ padding: 24 }}>
          <div style={{ fontSize: '0.55rem', letterSpacing: '0.3em', opacity: 0.4, marginBottom: 16, textTransform: 'uppercase' }}>Horaire</div>
          <div style={{ display: 'flex', gap: 12 }}>
            <ScheduleBlock label="Semaine" curfew={sched.weekday?.curfew || '—'} wake={sched.weekday?.wake || '—'} active={child?.schedule_type === 'weekday'} />
            <ScheduleBlock label="Fin de semaine" curfew={sched.weekend?.curfew || '—'} wake={sched.weekend?.wake || '—'} active={child?.schedule_type === 'weekend'} />
            <ScheduleBlock label="Congé" curfew={sched.holiday?.curfew || '—'} wake={sched.holiday?.wake || '—'} active={child?.schedule_type === 'holiday'} />
          </div>
          {schedule?.is_holiday && schedule?.holiday_name && (
            <div style={{ fontSize: '0.6rem', color: '#3b82f6', marginTop: 12, opacity: 0.7 }}>
              📅 {schedule.holiday_name}
            </div>
          )}
        </div>
      )}

      {/* ── Screens ── */}
      <div className="card" style={{ padding: 24 }}>
        <div style={{ fontSize: '0.55rem', letterSpacing: '0.3em', opacity: 0.4, marginBottom: 12, textTransform: 'uppercase' }}>Écrans</div>
        {status.screens.map(s => <ScreenRow key={s.key} screen={s} />)}
        {status.shared_blocked && (
          <div style={{ marginTop: 12, padding: '8px 14px', borderRadius: 10, background: 'rgba(255,59,48,0.08)', fontSize: '0.65rem', color: '#ff3b30' }}>
            Appareils partagés bloqués — un téléphone d'enfant est en ligne après le couvre-feu
          </div>
        )}
      </div>
    </motion.div>
  )
}
