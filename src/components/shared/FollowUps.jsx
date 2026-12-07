import React, { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { markFollowUpDone, useFollowUps } from '../../hooks/usePatients'
import { useEmployeeContext } from '../../hooks/useEmployeeContext'
import { errorMessage } from '../../api/client'
import { formatDate, isoDate, todayIso } from '../../utils/format'
import { useToast } from './Toast'
import { useConfirm } from './ConfirmDialog'
import Chevron from './Chevron'
import { FollowUpDue } from './FollowUpFields'
import '../../styles/shared/follow-up.css'

const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
const BRANCHES = ['All Branches', 'Ibaan', 'San Jose']
const SHOWN_PER_DAY = 2 // pet names written in a day box; the rest become "+N more"

// Patients the vet asked to come back, on a month calendar and in a list. Shared by the admin (all branches, with
// a branch filter) and staff (their own branch, scoped by the server). A follow-up is set in the consultation form
// and closes on its own when a visit bills the due service; "Mark done" closes it by hand.
export default function FollowUps() {
  const { session, branch: ownBranch } = useEmployeeContext()
  const isAdmin = session?.role === 'admin'
  const navigate = useNavigate()
  const showToast = useToast()
  const [ask, confirmBox] = useConfirm()
  const [branch, setBranch] = useState('All Branches')
  const { items, loading, error } = useFollowUps(isAdmin ? branch : '')
  const today = todayIso()
  const [month, setMonth] = useState(() => { const d = new Date(); return new Date(d.getFullYear(), d.getMonth(), 1) })
  const [selected, setSelected] = useState('') // a day picked on the calendar; '' lists every follow-up

  const byDay = useMemo(() => {
    const out = {}
    items.forEach((f) => { if (f.date) (out[f.date] = out[f.date] || []).push(f) })
    return out
  }, [items])

  const cells = useMemo(() => {
    const y = month.getFullYear()
    const m = month.getMonth()
    const blanks = Array.from({ length: month.getDay() }, () => null)
    const days = Array.from({ length: new Date(y, m + 1, 0).getDate() }, (_, i) => isoDate(new Date(y, m, i + 1)))
    return [...blanks, ...days]
  }, [month])

  const overdue = items.filter((f) => f.date && f.date < today).length
  const dueToday = (byDay[today] || []).length
  const listed = selected ? byDay[selected] || [] : items
  const shiftMonth = (n) => { setMonth((d) => new Date(d.getFullYear(), d.getMonth() + n, 1)); setSelected('') }
  const openPatient = (id) => navigate(`/${isAdmin ? 'admin' : 'employee'}/patients?followUp=${id}`)

  async function done(f) {
    const ok = await ask({
      title: 'Mark this follow-up as done?',
      message: <p><strong>{f.petName}</strong> will be taken off the follow-up list. Do this when the owner has come back, or will not come back.</p>,
      confirmLabel: 'Mark done'
    })
    if (!ok) return
    try {
      await markFollowUpDone(f.id)
      showToast(`${f.petName}'s follow-up was marked done.`)
    } catch (err) {
      showToast(errorMessage(err))
    }
  }

  return (
    <main id="main-content" tabIndex={-1} className="content">
      <div className="content-header">
        <h1>Follow-ups{isAdmin ? '' : ` · ${ownBranch}`}</h1>
        {isAdmin && (
          <div className="header-filters">
            <div className="select-wrapper">
              <select value={branch} onChange={(e) => setBranch(e.target.value)} aria-label="Branch">
                {BRANCHES.map((b) => <option key={b}>{b}</option>)}
              </select>
              <Chevron />
            </div>
          </div>
        )}
      </div>

      <div className="stats-grid">
        <div className="stat-card">
          <p className="stat-label">Waiting for a follow-up</p>
          <p className="stat-value">{items.length}</p>
        </div>
        <div className="stat-card">
          <p className="stat-label">Due today</p>
          <p className="stat-value">{dueToday}</p>
        </div>
        <div className="stat-card">
          <p className="stat-label">Overdue</p>
          <p className="stat-value">{overdue}</p>
        </div>
      </div>

      {error && <div className="load-error">Could not load the follow-ups.</div>}

      <div className="followups-layout">
        <section className="table-card" aria-label="Follow-up calendar">
          <div className="fu-calendar-head">
            <h2>{month.toLocaleDateString('en-US', { month: 'long', year: 'numeric' })}</h2>
            <div className="fu-nav">
              <button type="button" onClick={() => shiftMonth(-1)} aria-label="Previous month">‹</button>
              <button type="button" onClick={() => { const d = new Date(); setMonth(new Date(d.getFullYear(), d.getMonth(), 1)); setSelected(today) }}>Today</button>
              <button type="button" onClick={() => shiftMonth(1)} aria-label="Next month">›</button>
            </div>
          </div>
          <div className="fu-grid">
            {WEEKDAYS.map((w) => <div className="fu-weekday" key={w}>{w}</div>)}
            {cells.map((iso, i) => {
              if (!iso) return <div className="fu-day is-blank" key={`blank-${i}`} />
              const due = byDay[iso] || []
              const cls = ['fu-day', iso === today && 'is-today', iso === selected && 'is-selected',
                due.length && (iso < today ? 'has-overdue' : 'has-due')].filter(Boolean).join(' ')
              return (
                <button type="button" className={cls} key={iso} aria-pressed={iso === selected}
                  aria-label={`${formatDate(iso)}: ${due.length ? `${due.length} follow-up(s)` : 'no follow-ups'}`}
                  onClick={() => setSelected(iso === selected ? '' : iso)}>
                  <span className="fu-day-num">{Number(iso.slice(8))}</span>
                  {due.slice(0, SHOWN_PER_DAY).map((f) => <span className="fu-day-pet" key={f.id}>{f.petName}</span>)}
                  {due.length > SHOWN_PER_DAY && <span className="fu-day-more">+{due.length - SHOWN_PER_DAY} more</span>}
                </button>
              )
            })}
          </div>
        </section>

        <section className="table-card" aria-label="Follow-up list">
          <div className="fu-list-head">
            <h2>{selected ? formatDate(selected) : 'All follow-ups'}</h2>
            {selected && <button type="button" className="link-btn" onClick={() => setSelected('')}>Show all</button>}
          </div>
          {loading && <p className="empty-state">Loading follow-ups…</p>}
          {!loading && listed.length === 0 && (
            <p className="empty-state">{selected ? 'No follow-ups due on this day.' : 'No patients are waiting for a follow-up.'}</p>
          )}
          {listed.map((f) => (
            <div className="fu-item" key={f.id}>
              <div>
                <p className="fu-item-title">{f.petName} <span className="fu-item-sub">({f.petSpecie || 'pet'})</span></p>
                <p className="fu-item-sub">{f.service || 'Follow-up check'}</p>
                <p className="fu-item-sub">{f.ownerName}{f.ownerMobile ? ` · ${f.ownerMobile}` : ''}{isAdmin ? ` · ${f.branch}` : ''}</p>
              </div>
              <div className="fu-item-actions">
                <FollowUpDue date={f.date} />
                <button type="button" className="link-btn" onClick={() => openPatient(f.id)}>Open record</button>
                <button type="button" className="link-btn" onClick={() => done(f)}>Mark done</button>
              </div>
            </div>
          ))}
        </section>
      </div>
      {confirmBox}
    </main>
  )
}
