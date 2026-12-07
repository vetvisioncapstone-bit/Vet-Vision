import { useApprovalRequests, useSeenFollowUps, followUpSeenKey } from './useRequests'
import { useFollowUps } from './usePatients'
import { useSession } from './useSession'

// Everything the shared notification bell shows: follow-up flags (everyone) and, for the admin,
// pending delete / restock requests. Same shape the Topbar used with the localStorage version.
export function useNotifications() {
  const { session } = useSession()
  const isAdminContext = session?.role === 'admin'
  // Open follow-ups, soonest due first (the seen key reads followUpNote, so the service goes there too).
  const followUps = useFollowUps().items.map((f) => ({ ...f, followUpNote: f.service }))
  const requests = useApprovalRequests()
  const { seenKeys, markSeen } = useSeenFollowUps()

  const deleteRequests = isAdminContext ? requests.items.filter((r) => r.type !== 'restock') : []
  const restockRequests = isAdminContext ? requests.items.filter((r) => r.type === 'restock') : []

  return {
    followUps,
    seenKeys,
    followUpSeenKey,
    deleteRequests,
    restockRequests,
    totalCount: followUps.length + deleteRequests.length + restockRequests.length,
    isAdminContext,
    markFollowUpsSeen: () => markSeen(followUps.map(followUpSeenKey)),
    approveDeleteRequest: (id) => requests.approve(id),
    denyDeleteRequest: (id) => requests.deny(id),
    dismissRestockRequest: (id) => requests.dismiss(id),
    raiseDeleteRequest: (type, targetId, label, extra) => requests.raise({ type, targetId, label, extra }),
    raiseRestockRequest: (productId, productName) =>
      requests.raise({ type: 'restock', targetId: productId, label: productName })
  }
}
