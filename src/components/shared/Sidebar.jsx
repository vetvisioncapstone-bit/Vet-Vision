import React, { useState } from 'react'
import { NavLink } from 'react-router-dom'
import { useEmployeeContext } from '../../hooks/useEmployeeContext'
import { useSession } from '../../hooks/useSession'

const ICONS = {
  dashboard: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="3" width="7" height="7" rx="1.5" /><rect x="14" y="3" width="7" height="7" rx="1.5" /><rect x="3" y="14" width="7" height="7" rx="1.5" /><rect x="14" y="14" width="7" height="7" rx="1.5" /></svg>,
  salesAnalytics: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M3 17 9 11 13 15 21 7" /><path d="M15 7h6v6" /></svg>,
  inventory: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="7" width="18" height="13" rx="2" /><path d="M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" /><path d="M3 12h18" /></svg>,
  requests: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M9 11l3 3L22 4" /><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11" /></svg>,
  services: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M6 3v6a4 4 0 0 0 8 0V3" /><path d="M10 13v3a5 5 0 0 0 10 0v-2" /><circle cx="20" cy="12" r="2" /></svg>,
  forecasting: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 3" /></svg>,
  events: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m3 11 18-5v12L3 14v-3z" /><path d="M11.6 16.8a3 3 0 1 1-5.8-1.6" /></svg>,
  reports: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M4 20V10" /><path d="M12 20V4" /><path d="M20 20v-7" /></svg>,
  patients: <svg viewBox="0 0 24 24" fill="currentColor"><circle cx="7" cy="7" r="2.3" /><circle cx="12" cy="4.5" r="2.3" /><circle cx="17" cy="7" r="2.3" /><path d="M12 12c-3.5 0-6.5 2.4-6.5 5.4 0 2 1.7 3.1 3.6 2.4.9-.3 1.9-.5 2.9-.5s2 .2 2.9.5c1.9.7 3.6-.4 3.6-2.4C18.5 14.4 15.5 12 12 12Z" /></svg>,
  followUps: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="4" width="18" height="17" rx="2" /><path d="M16 2v4M8 2v4M3 10h18" /><path d="m9 15 2 2 4-4" /></svg>,
  userManagement: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M17 21v-2a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4v2" /><circle cx="10" cy="7" r="4" /><path d="M23 21v-2a4 4 0 0 0-3-3.87" /><path d="M16 3.13a4 4 0 0 1 0 7.75" /></svg>,
  systemSettings: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" /></svg>,
  feed: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m3 11 18-5v12L3 14v-3z" /><path d="M11.6 16.8a3 3 0 1 1-5.8-1.6" /></svg>,
  sales: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="9" cy="21" r="1" /><circle cx="20" cy="21" r="1" /><path d="M1 1h4l2.68 13.39a2 2 0 0 0 2 1.61h9.72a2 2 0 0 0 2-1.61L23 6H6" /></svg>,
  pin: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 17v5" /><path d="M9 10.76V6h-.5a1.5 1.5 0 0 1 0-3h7a1.5 1.5 0 0 1 0 3H15v4.76a2 2 0 0 0 1.11 1.79l1.78.9A2 2 0 0 1 19 15.24V17H5v-1.76a2 2 0 0 1 1.11-1.79l1.78-.9A2 2 0 0 0 9 10.76z" /></svg>,
  logout: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" /><polyline points="16 17 21 12 16 7" /><line x1="21" y1="12" x2="9" y2="12" /></svg>
}

const ADMIN_SECTIONS = [
  {
    label: 'Main',
    items: [
      { to: '/admin/dashboard', label: 'Dashboard', icon: ICONS.dashboard },
      { to: '/admin/sales-analytics', label: 'Sales analytics', icon: ICONS.salesAnalytics },
      { to: '/admin/inventory', label: 'Inventory', icon: ICONS.inventory },
      { to: '/admin/services', label: 'Services', icon: ICONS.services },
      { to: '/admin/forecasting', label: 'Forecasting', icon: ICONS.forecasting },
      { to: '/admin/events', label: 'Events', icon: ICONS.events }
    ]
  },
  {
    label: 'Reports',
    items: [
      { to: '/admin/reports', label: 'Reports', icon: ICONS.reports },
      { to: '/admin/patients', label: 'Patients', icon: ICONS.patients },
      { to: '/admin/follow-ups', label: 'Follow-ups', icon: ICONS.followUps },
      { to: '/admin/requests', label: 'Staff requests', icon: ICONS.requests }
    ]
  },
  {
    label: 'Settings',
    items: [
      { to: '/admin/user-management', label: 'User management', icon: ICONS.userManagement },
      { to: '/admin/system-settings', label: 'System settings', icon: ICONS.systemSettings }
    ]
  }
]

const EMPLOYEE_SECTIONS = [
  {
    label: 'Main',
    items: [
      { to: '/employee/dashboard', label: 'Dashboard', icon: ICONS.dashboard },
      { to: '/employee/feed', label: 'Feed', icon: ICONS.feed },
      { to: '/employee/sales', label: 'Sales', icon: ICONS.sales, need: 'sales' },
      { to: '/employee/inventory', label: 'Inventory', icon: ICONS.inventory },
      { to: '/employee/patients', label: 'Patients', icon: ICONS.patients },
      { to: '/employee/follow-ups', label: 'Follow-ups', icon: ICONS.followUps }
    ]
  }
]

export default function Sidebar({ role, open, onNavigate }) {
  const sections = role === 'admin' ? ADMIN_SECTIONS : EMPLOYEE_SECTIONS
  const { clearSession } = useSession()
  const { can } = useEmployeeContext()
  // Desktop only: the sidebar shows icons and opens on hover; pinned, it stays open. Remembered per browser.
  const [pinned, setPinned] = useState(() => { try { return localStorage.getItem('vvSidebarPinned') === '1' } catch { return false } })

  function togglePin() {
    setPinned((v) => {
      try { localStorage.setItem('vvSidebarPinned', v ? '0' : '1') } catch { /* private window: pin lasts this visit */ }
      return !v
    })
  }

  function handleLogout(e) {
    e.preventDefault()
    clearSession()
  }

  return (
    <aside className={`sidebar${open ? ' open' : ''}${pinned ? ' pinned' : ''}`} id="sidebar">
      <div className="sidebar-logo">
        <img src="/Images/VET%20Vision.png" alt="Vet Vision logo" className="sidebar-logo-img logo-expanded" />
        <img src="/Images/EcovetLogo%201.png" alt="Vet Vision icon" className="sidebar-logo-icon logo-collapsed" />
        <button
          type="button"
          className="sidebar-pin"
          aria-pressed={pinned}
          aria-label={pinned ? 'Unpin sidebar' : 'Pin sidebar open'}
          title={pinned ? 'Unpin: show icons only' : 'Pin: keep the menu open'}
          onClick={togglePin}
        >
          {ICONS.pin}
        </button>
      </div>

      <nav className="sidebar-nav">
        {sections.map(section => (
          <div className="nav-section" key={section.label}>
            <p className="nav-label">{section.label}</p>
            {section.items.filter(item => !item.need || can(item.need)).map(item => (
              <NavLink
                key={item.to}
                to={item.to}
                className={({ isActive }) => `nav-item${isActive ? ' active' : ''}`}
                data-page={item.label}
                onClick={onNavigate}
              >
                {item.icon}
                <span>{item.label}</span>
              </NavLink>
            ))}
          </div>
        ))}
      </nav>

      <a href="/" className="logout-link" id="logoutBtn" onClick={handleLogout}>
        {ICONS.logout}
        <span>Log out</span>
      </a>
    </aside>
  )
}
