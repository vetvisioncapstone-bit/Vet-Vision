import React, { useState } from 'react'
import { api } from '../../api/client'
import { useAnalytics } from '../../hooks/useAnalytics'

// "What this means": a few AI-written insights from the figures on this page (analytics/insights.py). The server
// checks every number against those figures first; when the AI is off, busy or fails that check, it sends the
// system's own summary instead.
export default function InsightsCard({ page, branch }) {
  const { data, loading, error } = useAnalytics('insights', { page, branch })
  const [rated, setRated] = useState(null)
  const rate = (helpful) => {
    setRated(helpful)
    api.post('/analytics/insights/rate/', { page, helpful }).catch(() => setRated(null))
  }
  if (error || (data && !data.insights.length)) return null
  return (
    <section className="table-card insights-card" aria-busy={loading}>
      <div className="card-head">
        <h2>What this means</h2>
        {data && (
          <p className="card-note">
            {data.source === 'ai'
              ? 'Written by AI (Google Gemini) from the figures on this page. Every number was checked against them.'
              : 'Summary written by the system from the figures on this page (AI insights are not available right now).'}
            {' '}Suggestions only: the final decision is yours.
          </p>
        )}
      </div>
      {loading ? <p className="card-note">Reading the figures…</p> : (
        <>
          <ul className="insights-list">
            {data.insights.map((i) => (
              <li key={i.title}>
                <b>{i.title}.</b> {i.text}
                <span className="insight-action">Suggested: {i.action}</span>
              </li>
            ))}
          </ul>
          {data.source === 'ai' && (
            <p className="insights-rate">
              {rated === null ? (
                <>Were these useful?{' '}
                  <button type="button" className="link-btn" onClick={() => rate(true)}>Yes</button>{' · '}
                  <button type="button" className="link-btn" onClick={() => rate(false)}>No</button></>
              ) : 'Thanks, your rating was saved.'}
            </p>
          )}
        </>
      )}
    </section>
  )
}
