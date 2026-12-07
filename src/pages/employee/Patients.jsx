import React, { useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { markFollowUpDone, usePatient, usePatients } from '../../hooks/usePatients'
import { useServiceCatalog } from '../../hooks/useInventory'
import FollowUpFields, { FollowUpDue, NO_FOLLOW_UP, followUpPayload } from '../../components/shared/FollowUpFields'
import PurchaseEntry, { historyOf } from '../../components/shared/PurchaseEntry'
import { useDebounced } from '../../hooks/useDebounced'
import { getLastVisitDate } from '../../utils/visits'
import { useToast } from '../../components/shared/Toast'
import { useEmployeeContext } from '../../hooks/useEmployeeContext'
import { useApprovalRequests } from '../../hooks/useRequests'
import { errorMessage } from '../../api/client'
import '../../styles/admin/inventory.css'
import '../../styles/employee/employee-patients.css'
import { ageFromDob, formatDate, formatPrice, todayIso, dash, getStatusClass } from '../../utils/format'

import Dialog from '../../components/shared/Dialog'
import Pagination from '../../components/shared/Pagination'
import AvailedItemsPicker, { toPayload } from '../../components/shared/AvailedItemsPicker'
import { onActivate } from '../../utils/a11y'
import { useConfirm } from '../../components/shared/ConfirmDialog'
import WeightInput, { withKg } from '../../components/shared/WeightInput'
import Clock from '../../components/shared/Clock'
import UploadList from '../../components/shared/UploadList'
import { PrescriptionFields, newPrescription } from '../admin/Prescription'
// ==================== HELPERS ====================
// The same API-backed patients as the admin Patients page; the server scopes them to this employee's own branch.
// What shows depends on the position (`can`, core/permissions.py): front desk registers and edits patients, vets and
// assistants log visits, only vets add prescriptions and laboratory results, and positions without sales bill
// services only. Those who log visits can ask for a follow-up (service and date); it shows on the Follow-ups page.
// No printing here; visits still count on the dashboard.

const PAGE_SIZE = 50

const EMPTY_PATIENT_FORM = {
  ownerName: '', ownerSurname: '', ownerEmail: '', ownerAddress: '', ownerMobile: '',
  petName: '', petSpecie: '', petBreed: '', petSex: '', petDob: '', petAge: '', petMarking: ''
}

const EMPTY_CONSULT_FORM = { date: '', weight: '', notes: '', remarks: '', availedItems: [], prescription: null, labResults: [], waivers: [], followUp: NO_FOLLOW_UP }

export default function Patients() {
  const [ask, confirmBox] = useConfirm() // styled "are you sure?" box for deletes
  const showToast = useToast()
  const { branch, can } = useEmployeeContext()
  const { raise } = useApprovalRequests()
  const { data: serviceCatalog } = useServiceCatalog()
  const [saving, setSaving] = useState(false)
  const [page, setPage] = useState(1)
  const deepLinkHandledRef = useRef(false)
  const [searchParams] = useSearchParams()

  const [searchInput, setSearchInput] = useState('')
  const searchTerm = useDebounced(searchInput.trim()) // what goes to the server

  // Staff are already limited to their branch by the server; it also does the searching and paging.
  const {
    items: patients, loading, total: totalPatients, totalPages: serverTotalPages, stats: serverStats,
    create, update, addConsultation
  } = usePatients({ page, pageSize: PAGE_SIZE, q: searchTerm })

  const [modalOpen, setModalOpen] = useState(false)
  const [editingId, setEditingId] = useState(null)
  const [form, setForm] = useState(EMPTY_PATIENT_FORM)

  const [detailPatientId, setDetailPatientId] = useState(null)
  const [consultForm, setConsultForm] = useState(EMPTY_CONSULT_FORM)
  const [pickerKey, setPickerKey] = useState(0)
  // Empty form and a fresh item picker (its half-chosen type, item and price go too).
  const clearConsultation = () => { setConsultForm({ ...EMPTY_CONSULT_FORM, date: todayIso() }); setPickerKey((k) => k + 1) }

  const totalPages = serverTotalPages
  const currentPage = Math.min(page, totalPages)
  const pagePatients = patients
  useEffect(() => { setPage(1) }, [searchTerm])

  const statTotalPatients = serverStats?.total ?? 0
  const statFollowUpNeeded = serverStats?.followUpNeeded ?? 0

  // List rows leave out attached images; fetch the open patient in full.
  const { patient: detailFromServer } = usePatient(detailPatientId)
  const detailPatient = useMemo(
    () => detailFromServer || patients.find(p => p.id === detailPatientId) || null,
    [detailFromServer, patients, detailPatientId]
  )

  function openAddModal() {
    setEditingId(null)
    setForm(EMPTY_PATIENT_FORM)
    setModalOpen(true)
  }

  function openEditModal(patient) {
    setEditingId(patient.id)
    setForm({
      ownerName: patient.ownerName || '',
      ownerSurname: patient.ownerSurname || '',
      ownerEmail: patient.ownerEmail || '',
      ownerAddress: patient.ownerAddress || '',
      ownerMobile: patient.ownerMobile || '',
      petName: patient.petName || '',
      petSpecie: patient.petSpecie || '',
      petBreed: patient.petBreed || '',
      petSex: patient.petSex || '',
      petDob: patient.petDob || '',
      petAge: patient.petAge ?? '',
      petMarking: patient.petMarking || ''
    })
    setModalOpen(true)
  }

  function closeModal() {
    setModalOpen(false)
    setEditingId(null)
  }

  function openDetailModal(patient) {
    setDetailPatientId(patient.id)
    clearConsultation()
  }

  function closeDetailModal() {
    setDetailPatientId(null)
  }

  async function handleSubmit(e) {
    e.preventDefault()
    if (saving) return

    const patientData = {
      ownerName: form.ownerName.trim(),
      ownerSurname: form.ownerSurname.trim(),
      ownerEmail: form.ownerEmail.trim().toLowerCase(),
      ownerAddress: form.ownerAddress.trim(),
      ownerMobile: form.ownerMobile.trim(),
      petName: form.petName.trim(),
      petSpecie: form.petSpecie,
      petBreed: form.petBreed.trim(),
      petSex: form.petSex,
      petDob: form.petDob || null,
      petAge: form.petAge === '' ? null : Number(form.petAge),
      petMarking: form.petMarking.trim(),
      branch
    }

    setSaving(true)
    try {
      if (editingId) {
        await update(editingId, patientData)
        showToast(`"${patientData.petName}" was updated.`)
        closeModal()
      } else {
        const newPatient = await create(patientData)
        showToast(`"${patientData.petName}" was added.`)
        closeModal()
        openDetailModal(newPatient)
      }
    } catch (err) {
      showToast(errorMessage(err))
    } finally {
      setSaving(false)
    }
  }

  async function handleDeleteRequest(patient) {
    if (!(await ask({ title: 'Ask to delete this record?', message: <p>The admin gets a request to delete <strong>{patient.petName}</strong>'s record. Nothing is deleted until they approve.</p>, confirmLabel: 'Send request' }))) return
    try {
      await raise({
        type: 'patient',
        targetId: patient.id,
        label: `${patient.petName} (${patient.ownerName} ${patient.ownerSurname})`
      })
      showToast(`Delete request for "${patient.petName}" sent to the admin.`)
      closeDetailModal()
    } catch (err) {
      showToast(errorMessage(err))
    }
  }

  async function handleConsultationSubmit(e) {
    e.preventDefault()
    if (!detailPatient || saving) return

    setSaving(true)
    try {
      await addConsultation(detailPatient.id, {
        date: consultForm.date,
        weight: withKg(consultForm.weight),
        notes: consultForm.notes.trim(),
        remarks: consultForm.remarks.trim(),
        availedItems: toPayload(consultForm.availedItems),
        labResults: consultForm.labResults.map(({ name, dataUrl }) => ({ name, image: dataUrl })),
        waivers: consultForm.waivers.map(({ name, dataUrl }) => ({ name, image: dataUrl })),
        prescription: consultForm.prescription && { ...consultForm.prescription, nextAppointment: consultForm.prescription.nextAppointment || null },
        ...followUpPayload(consultForm.followUp)
      })
      clearConsultation()
      showToast('Consultation logged.')
    } catch (err) {
      showToast(errorMessage(err))
    } finally {
      setSaving(false)
    }
  }

  async function handleFollowUpDone(patient) {
    if (!(await ask({ title: 'Mark this follow-up as done?', message: <p><strong>{patient.petName}</strong> will be taken off the follow-up list. A visit that bills the due service does this on its own.</p>, confirmLabel: 'Mark done' }))) return
    try {
      await markFollowUpDone(patient.id)
      showToast(`${patient.petName}'s follow-up was marked done.`)
    } catch (err) {
      showToast(errorMessage(err))
    }
  }

  const { patient: deepLinkPatient } = usePatient(searchParams.get('followUp'))

  // Landing here from a notification bell click on another page links to
  // /employee/patients?followUp=<id> - jump straight to that patient.
  useEffect(() => {
    const followUpParamId = searchParams.get('followUp')
    if (!followUpParamId) {
      deepLinkHandledRef.current = false
      return
    }
    if (deepLinkHandledRef.current) return
    if (deepLinkPatient) {
      deepLinkHandledRef.current = true
      openDetailModal(deepLinkPatient)
    }
    // The patient loads asynchronously; re-check when it arrives.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams, deepLinkPatient])

  return (
    <main id="main-content" tabIndex={-1} className="content">
      <div className="content-header">
        <h1>Patients · {branch}</h1>
        <Clock />
      </div>

      <div className="scope-banner">
        <p>You are viewing patients registered at your branch only.</p>
      </div>

      <div className="stats-grid">
        <div className="stat-card">
          <p className="stat-label">Total patients</p>
          <p className="stat-value">{statTotalPatients}</p>
        </div>
        <div className="stat-card">
          <p className="stat-label">Follow-up needed</p>
          <p className="stat-value">{statFollowUpNeeded}</p>
        </div>
      </div>

      <div className="table-card">
        <div className="table-card-header">
          <h2>Patient records</h2>
          <div className="header-filters">
            <div className="search-wrapper">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="11" cy="11" r="7" /><line x1="21" y1="21" x2="16.65" y2="16.65" /></svg>
              <input type="text" aria-label="Search patients or owners" autoComplete="off" placeholder="Search patient or owner" value={searchInput} onChange={(e) => setSearchInput(e.target.value)} />
            </div>
            {can('patients.edit') && (
              <button className="new-btn" onClick={openAddModal}>
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><line x1="12" y1="5" x2="12" y2="19" /><line x1="5" y1="12" x2="19" y2="12" /></svg>
                <span>New patient</span>
              </button>
            )}
          </div>
        </div>

        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Patient</th>
                <th>Owner</th>
                <th>Species</th>
                <th>Last visit</th>
              </tr>
            </thead>
            <tbody>
              {loading && patients.length === 0 ? (
                <tr><td colSpan="4" className="empty-state">Loading patients…</td></tr>
              ) : patients.length === 0 && !searchTerm ? (
                <tr><td colSpan="4" className="empty-state">No patients for this branch yet. Click "New patient" to add one.</td></tr>
              ) : patients.length === 0 ? (
                <tr><td colSpan="4" className="empty-state">No patients match your search.</td></tr>
              ) : pagePatients.map(p => (
                <tr className="patient-row" key={p.id} tabIndex={0} aria-label={`Open ${p.petName}'s record`} onKeyDown={onActivate(() => openDetailModal(p))} onClick={() => openDetailModal(p)}>
                  <td>
                    {dash(p.petName)}
                    {/* Nearly every pet is Active, so only a status worth noticing gets a pill. */}
                    {p.status && p.status !== 'Active' && <span className={`status-pill ${getStatusClass(p.status)}`}>{p.status}</span>}
                  </td>
                  <td>{dash(`${p.ownerName || ''} ${p.ownerSurname || ''}`.trim())}</td>
                  <td>{dash(p.petSpecie)}</td>
                  <td>{formatDate(getLastVisitDate(p))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <Pagination page={currentPage} pageSize={PAGE_SIZE} total={totalPatients} onPage={setPage} />
      </div>

      {/* Add / Edit patient modal */}
      <Dialog open={!!modalOpen} onClose={closeModal} label={editingId ? 'Edit patient' : 'New patient'}>
        <div className="modal patient-modal" onClick={(e) => e.stopPropagation()}>
          <div className="modal-header">
            <h2>{editingId ? 'Edit patient' : 'New patient'}</h2>
            <button className="modal-close" aria-label="Close" onClick={closeModal}>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><line x1="18" y1="6" x2="6" y2="18" /><line x1="6" y1="6" x2="18" y2="18" /></svg>
            </button>
          </div>

          <form className="modal-body" onSubmit={handleSubmit}>
            <div className="form-row">
              <div className="form-group">
                <label className="form-label" htmlFor="src-pages-employee-patients-f1">Owner name <span className="required">*</span></label>
                <input id="src-pages-employee-patients-f1" autoComplete="given-name" type="text" className="form-input" required value={form.ownerName} onChange={(e) => setForm(f => ({ ...f, ownerName: e.target.value }))} />
              </div>
              <div className="form-group">
                <label className="form-label" htmlFor="src-pages-employee-patients-f2">Owner surname <span className="required">*</span></label>
                <input id="src-pages-employee-patients-f2" autoComplete="family-name" type="text" className="form-input" required value={form.ownerSurname} onChange={(e) => setForm(f => ({ ...f, ownerSurname: e.target.value }))} />
              </div>
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="src-pages-employee-patients-f3">Owner email <span className="optional">(optional)</span></label>
              <input id="src-pages-employee-patients-f3" autoComplete="email" type="email" className="form-input" value={form.ownerEmail} onChange={(e) => setForm(f => ({ ...f, ownerEmail: e.target.value }))} />
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="src-pages-employee-patients-f4">Owner address <span className="required">*</span></label>
              <input id="src-pages-employee-patients-f4" autoComplete="street-address" type="text" className="form-input" required value={form.ownerAddress} onChange={(e) => setForm(f => ({ ...f, ownerAddress: e.target.value }))} />
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="src-pages-employee-patients-f5">Mobile No. <span className="required">*</span></label>
              <input id="src-pages-employee-patients-f5" autoComplete="tel" type="tel" className="form-input" required value={form.ownerMobile} onChange={(e) => setForm(f => ({ ...f, ownerMobile: e.target.value }))} />
            </div>
            <div className="form-row">
              <div className="form-group">
                <label className="form-label" htmlFor="src-pages-employee-patients-f6">Pet name <span className="required">*</span></label>
                <input id="src-pages-employee-patients-f6" type="text" className="form-input" required value={form.petName} onChange={(e) => setForm(f => ({ ...f, petName: e.target.value }))} />
              </div>
              <div className="form-group">
                <label className="form-label" htmlFor="src-pages-employee-patients-f7">Species <span className="required">*</span></label>
                <div className="form-select-wrapper">
                  <select id="src-pages-employee-patients-f7" className="form-input" required value={form.petSpecie} onChange={(e) => setForm(f => ({ ...f, petSpecie: e.target.value }))}>
                    <option value="" disabled hidden></option>
                    <option>Dog</option>
                    <option>Cat</option>
                    <option>Other</option>
                  </select>
                  <svg className="form-select-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="6 9 12 15 18 9" /></svg>
                </div>
              </div>
            </div>
            <div className="form-row">
              <div className="form-group">
                <label className="form-label" htmlFor="src-pages-employee-patients-f8">Breed <span className="required">*</span></label>
                <input id="src-pages-employee-patients-f8" type="text" className="form-input" required value={form.petBreed} onChange={(e) => setForm(f => ({ ...f, petBreed: e.target.value }))} />
              </div>
              <div className="form-group">
                <label className="form-label" htmlFor="src-pages-employee-patients-f9">Sex <span className="required">*</span></label>
                <div className="form-select-wrapper">
                  <select id="src-pages-employee-patients-f9" className="form-input" required value={form.petSex} onChange={(e) => setForm(f => ({ ...f, petSex: e.target.value }))}>
                    <option value="" disabled hidden></option>
                    <option>Male</option>
                    <option>Female</option>
                  </select>
                  <svg className="form-select-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="6 9 12 15 18 9" /></svg>
                </div>
              </div>
            </div>
            <div className="form-row">
              <div className="form-group">
                <label className="form-label" htmlFor="src-pages-employee-patients-f10">Date of birth <span className="optional">(optional)</span></label>
                <input id="src-pages-employee-patients-f10" type="date" className="form-input" max={todayIso()} value={form.petDob} onChange={(e) => setForm(f => ({ ...f, petDob: e.target.value, petAge: ageFromDob(e.target.value) }))} />
              </div>
              <div className="form-group">
                <label className="form-label" htmlFor="src-pages-employee-patients-f11">Age in years <span className="optional">(from the birth date)</span></label>
                <input id="src-pages-employee-patients-f11" type="number" className="form-input" min="0" value={form.petAge} onChange={(e) => setForm(f => ({ ...f, petAge: e.target.value }))} />
              </div>
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="src-pages-employee-patients-f12">Color &amp; marking <span className="optional">(optional)</span></label>
              <input id="src-pages-employee-patients-f12" type="text" className="form-input" value={form.petMarking} onChange={(e) => setForm(f => ({ ...f, petMarking: e.target.value }))} />
            </div>

            <div className="patient-form-actions">
              <button type="button" className="patient-cancel-btn" onClick={closeModal}>Cancel</button>
              <button type="submit" className="patient-save-btn" disabled={saving}>{editingId ? 'Save changes' : 'Add patient'}</button>
            </div>
          </form>
        </div>
      </Dialog>

      {/* Patient detail modal */}
      <Dialog open={!!detailPatient} onClose={closeDetailModal} label="Patient details">
        {detailPatient && (
          <div className="modal patient-detail-modal" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <div>
                <h2>{detailPatient.petName}</h2>
                <p className="detail-owner-sub">{detailPatient.ownerName} {detailPatient.ownerSurname}</p>
              </div>
              <button className="modal-close" aria-label="Close" onClick={closeDetailModal}>
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><line x1="18" y1="6" x2="6" y2="18" /><line x1="6" y1="6" x2="18" y2="18" /></svg>
              </button>
            </div>

            <div className="modal-body detail-modal-body">
              <div className="detail-info-grid">
                <p className="detail-info-sub">Email: {dash(detailPatient.ownerEmail)}</p>
                <p className="detail-info-sub">Mobile: {dash(detailPatient.ownerMobile)}</p>
                <p className="detail-info-sub">Address: {dash(detailPatient.ownerAddress)}</p>
                <p className="detail-info-sub">Pet: {dash(detailPatient.petSpecie)} — {dash(detailPatient.petBreed)}, {dash(detailPatient.petSex)}</p>
                <p className="detail-info-sub">Age: {detailPatient.petAge === '' || detailPatient.petAge == null ? '—' : `${detailPatient.petAge} yr(s)`} · Color &amp; marking: {dash(detailPatient.petMarking)}</p>
                <p className="detail-info-sub">Last visit: {formatDate(getLastVisitDate(detailPatient))}</p>
                <span className={`status-pill ${getStatusClass(detailPatient.status)}`}>{detailPatient.status}</span>
                {detailPatient.status === 'Follow-up needed' && (
                  <p className="detail-info-sub">
                    {detailPatient.followUpNote ? `Follow-up for: ${detailPatient.followUpNote} ` : ''}<FollowUpDue date={detailPatient.followUpDate} />
                    {(can('consult') || can('patients.edit')) && <> <button type="button" className="link-btn follow-up-done" onClick={() => handleFollowUpDone(detailPatient)}>Mark done</button></>}
                  </p>
                )}
                <div className="detail-action-btns">
                  {can('patients.edit') && (
                    <button type="button" className="detail-edit-btn" onClick={() => { closeDetailModal(); openEditModal(detailPatient) }}>
                      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" /><path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L12 15l-4 1 1-4Z" /></svg>
                      <span>Edit info</span>
                    </button>
                  )}
                  <button type="button" className="row-action-btn delete" aria-label="Request deletion" onClick={() => handleDeleteRequest(detailPatient)}>
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="3 6 5 6 21 6" /><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" /><path d="M10 11v6" /><path d="M14 11v6" /><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" /></svg>
                  </button>
                </div>
              </div>

              {can('consult') && <>
              <h3 className="detail-history-title">New consultation</h3>
              <form className="consultation-form" onSubmit={handleConsultationSubmit}>
                <div className="form-row">
                  <div className="form-group">
                    <label className="form-label" htmlFor="src-pages-employee-patients-f13">Date <span className="required">*</span></label>
                    <input id="src-pages-employee-patients-f13" type="date" className="form-input" required value={consultForm.date} onChange={(e) => setConsultForm(f => ({ ...f, date: e.target.value }))} />
                  </div>
                  <div className="form-group">
                    <label className="form-label" htmlFor="src-pages-employee-patients-f14">Weight</label>
                    <WeightInput id="src-pages-employee-patients-f14" value={consultForm.weight} onChange={(v) => setConsultForm(f => ({ ...f, weight: v }))} />
                  </div>
                </div>
                <div className="form-group">
                  <label className="form-label" htmlFor="src-pages-employee-patients-f15">Treatment / findings <span className="required">*</span></label>
                  <textarea id="src-pages-employee-patients-f15" className="form-input" rows="3" required value={consultForm.notes} onChange={(e) => setConsultForm(f => ({ ...f, notes: e.target.value }))}></textarea>
                </div>
                <div className="form-group">
                  <label className="form-label" htmlFor="src-pages-employee-patients-f16">Remarks</label>
                  <input id="src-pages-employee-patients-f16" type="text" className="form-input" value={consultForm.remarks} onChange={(e) => setConsultForm(f => ({ ...f, remarks: e.target.value }))} />
                </div>
                <div className="form-group" role="group" aria-labelledby="staffConsultItems">
                  <span className="form-label" id="staffConsultItems">Services / products</span>
                  <AvailedItemsPicker key={pickerKey} branch={detailPatient.branch} weight={consultForm.weight} items={consultForm.availedItems}
                    servicesOnly={!can('sales')} onChange={(availedItems) => setConsultForm(f => ({ ...f, availedItems }))} />
                </div>
                {can('clinical') && <>
                  <div className="form-group">
                    <span className="form-label">Prescription</span>
                    {consultForm.prescription
                      ? <PrescriptionFields value={consultForm.prescription} onChange={(prescription) => setConsultForm(f => ({ ...f, prescription }))}
                          onRemove={() => setConsultForm(f => ({ ...f, prescription: null }))} />
                      : (
                        <div className="file-upload-row">
                          <button type="button" className="file-upload-btn" onClick={() => setConsultForm(f => ({ ...f, prescription: newPrescription() }))}>
                            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="m10.5 20.5 10-10a4.95 4.95 0 1 0-7-7l-10 10a4.95 4.95 0 1 0 7 7Z" /><path d="m8.5 8.5 7 7" /></svg>
                            <span>Write prescription</span>
                          </button>
                        </div>
                      )}
                  </div>
                  <UploadList id="staffLabResults" label="Laboratory test results" accept="image/*" noun="laboratory pictures"
                    items={consultForm.labResults} onChange={(labResults) => setConsultForm(f => ({ ...f, labResults }))} onTooMany={showToast} />
                </>}
                <UploadList id="staffWaivers" label="Signed waiver" accept="image/*,.pdf" noun="waivers"
                  items={consultForm.waivers} onChange={(waivers) => setConsultForm(f => ({ ...f, waivers }))} onTooMany={showToast} />
                <FollowUpFields idPrefix="staffFollowUp" visitDate={consultForm.date} services={serviceCatalog} value={consultForm.followUp}
                  onChange={(followUp) => setConsultForm(f => ({ ...f, followUp }))} />
                <div className="consultation-form-actions">
                  <button type="button" className="patient-cancel-btn" onClick={() => { clearConsultation(); showToast('Consultation entry cleared.') }}>Cancel</button>
                  <button type="submit" className="patient-save-btn" disabled={saving}>Save consultation</button>
                </div>
              </form>
              </>}

              <h3 className="detail-history-title">History</h3>
              <div className="consultation-history">
                {historyOf(detailPatient).length === 0 ? (
                  <p className="empty-state">No consultations logged yet.</p>
                ) : historyOf(detailPatient).map(c => c.kind === 'purchase' ? <PurchaseEntry key={c.id} purchase={c} /> : (
                  <div className="consultation-item" key={c.id}>
                    <div className="consultation-item-head">
                      <span>
                        <span className="consultation-date">{formatDate(c.date)}</span>
                        {c.weight && <span className="consultation-weight">{c.weight}</span>}
                      </span>
                    </div>
                    <p className="consultation-field">{c.notes}</p>
                    {c.services && <p className="consultation-field"><span className="consultation-field-label">Availed:</span> {c.services}</p>}
                    {c.totalPrice ? <p className="consultation-total">Total: {formatPrice(c.totalPrice)}</p> : null}
                    {c.remarks && <p className="consultation-remarks">{c.remarks}</p>}
                    {c.prescription && (
                      <div className="consultation-rx">
                        <p className="consultation-field-label">Prescription{c.diagnosis ? ` · ${c.diagnosis}` : ''}</p>
                        <p className="consultation-rx-text">{c.prescription.rx}</p>
                      </div>
                    )}
                    {c.followUp && <span className="follow-up-pill">Follow-up needed{c.followUpNote ? `: ${c.followUpNote}` : ''}{c.followUpDate ? ` on ${formatDate(c.followUpDate)}` : ''}</span>}
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}
      </Dialog>
      {confirmBox}
    </main>
  )
}
