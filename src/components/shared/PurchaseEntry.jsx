import React from 'react'
import { formatDate, formatPrice } from '../../utils/format'
import '../../styles/shared/consult-extras.css'

// A pet's history: its consultations and the products bought for it at the counter, newest first. Products handed
// out in a consultation are listed with that consultation, not again here (the server leaves them out).
export function historyOf(patient) {
  const visits = (patient.consultations || []).map((c) => ({ ...c, kind: 'visit' }))
  const bought = (patient.purchases || []).map((p) => ({ ...p, kind: 'purchase' }))
  return [...visits, ...bought].sort((a, b) => (b.date || '').localeCompare(a.date || '') || String(b.id).localeCompare(String(a.id)))
}

export default function PurchaseEntry({ purchase }) {
  return (
    <div className="consultation-item purchase-item">
      <div className="consultation-item-head">
        <span>
          <span className="consultation-date">{formatDate(purchase.date)}</span>
          <span className="purchase-tag">Counter purchase</span>
        </span>
      </div>
      <p className="consultation-field">{purchase.items.map((i) => `${i.name} x${i.quantity}`).join(', ')}</p>
      <p className="consultation-total">Total: {formatPrice(purchase.total)}</p>
    </div>
  )
}
