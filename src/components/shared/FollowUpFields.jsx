import React from 'react'
import { addDays, formatDate, todayIso } from '../../utils/format'
import '../../styles/shared/follow-up.css'

export const NO_FOLLOW_UP = { on: false, service: '', date: '' }

// What the consultation form sends for its follow-up block.
export const followUpPayload = (f) => ({ followUp: f.on, followUpNote: f.on ? f.service : '', followUpDate: f.on ? f.date : null })

// "Due Oct 8, 2026" in amber, red once the day has passed; follow-ups set before dates were asked for have none.
export function FollowUpDue({ date }) {
  if (!date) return <span className="follow-up-due">No date set</span>
  const overdue = date < todayIso()
  return <span className={`follow-up-due${overdue ? ' is-overdue' : ''}`}>{overdue ? 'Overdue since' : 'Due'} {formatDate(date)}</span>
}

// The consultation form's follow-up block. Ticking it asks for the service that is due and the day the pet should
// come back (after this visit); the patient then shows on the Follow-ups calendar and in the notification bell.
export default function FollowUpFields({ idPrefix, visitDate, services, value, onChange }) {
  const set = (key) => (e) => onChange({ ...value, [key]: e.target.value })
  return (
    <div className="follow-up-block">
      <label className="follow-up-check">
        <input type="checkbox" checked={value.on} onChange={(e) => onChange(e.target.checked ? { ...value, on: true } : NO_FOLLOW_UP)} />
        <span>This patient needs a follow-up visit</span>
      </label>
      {value.on && (
        <div className="form-row">
          <div className="form-group">
            <label className="form-label" htmlFor={`${idPrefix}Service`}>Service needed <span className="required">*</span></label>
            <div className="form-select-wrapper">
              <select id={`${idPrefix}Service`} className="form-input" autoFocus required value={value.service} onChange={set('service')}>
                <option value="" disabled hidden>Select service</option>
                {(services || []).map((s) => <option key={s.id} value={s.name}>{s.name}</option>)}
              </select>
              <svg className="form-select-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="6 9 12 15 18 9" /></svg>
            </div>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${idPrefix}Date`}>Follow-up date <span className="required">*</span></label>
            <input id={`${idPrefix}Date`} type="date" className="form-input" required min={addDays(visitDate || todayIso(), 1)}
              value={value.date} onChange={set('date')} />
          </div>
        </div>
      )}
    </div>
  )
}
