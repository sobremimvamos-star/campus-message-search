import client from './client'

export function getCalendarOverview(params) {
  return client.get('/calendar', { params })
}

export function createCalendarTask(payload) {
  return client.post('/calendar/tasks', payload)
}

export function updateCalendarTask(id, fields) {
  return client.patch(`/calendar/tasks/${id}`, fields)
}

export function deleteCalendarTask(id) {
  return client.delete(`/calendar/tasks/${id}`)
}

export function getCalendarReminders(days = 1) {
  return client.get('/calendar/reminders', { params: { days } })
}

export function exportCalendarIcsUrl({ start, end, includeNotices = true } = {}) {
  const sp = new URLSearchParams()
  if (start) sp.set('start', start)
  if (end) sp.set('end', end)
  sp.set('include_notices', String(includeNotices))
  const qs = sp.toString()
  return `/api/calendar/export.ics${qs ? `?${qs}` : ''}`
}
