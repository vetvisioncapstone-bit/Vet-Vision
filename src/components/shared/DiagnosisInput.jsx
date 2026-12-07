import React from 'react'
import { useSession } from '../../hooks/useSession'
import { useResource } from '../../api/store'

// The consultation's diagnosis, or the reason for the visit ("Healthy (routine visit)" when nothing is wrong).
// Required on every visit: the Forecasting page counts illnesses from it. Diagnoses already on record are offered
// as suggestions (most used first) so the same illness is written the same way each time.
export default function DiagnosisInput({ id, value, onChange }) {
  const { session } = useSession()
  const { data } = useResource('/diagnoses/', { enabled: !!session })
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={id}>Diagnosis / reason for visit <span className="required">*</span></label>
      <input id={id} className="form-input" list={`${id}-options`} required maxLength={200} autoComplete="off"
        placeholder="Type or pick one, e.g. Skin allergy, or Healthy (routine visit)"
        value={value} onChange={(e) => onChange(e.target.value)} />
      <datalist id={`${id}-options`}>
        {(data || []).map((d) => <option key={d} value={d} />)}
      </datalist>
    </div>
  )
}
