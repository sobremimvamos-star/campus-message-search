import client from './client'

export function listCaptures(status = 'pending', limit = 100) {
  return client.get('/captures', { params: { status, limit } })
}

export function getWatcherStatus() {
  return client.get('/captures/watcher')
}

export function toggleWatcher(enabled) {
  return client.post('/captures/watcher', { enabled })
}

export function ingestText(raw_text, { source_type = 'manual_text', source_label = '手动粘贴' } = {}) {
  return client.post('/captures/text', { raw_text, source_type, source_label, skip_dedup: true })
}

export function ingestImageBase64(image_base64, { source_type = 'manual_image', source_label = '截图 OCR' } = {}) {
  return client.post('/captures/image', { image_base64, source_type, source_label, skip_dedup: true })
}

export function updateCapture(id, fields) {
  return client.patch(`/captures/${id}`, fields)
}

export function retractCapture(id) {
  return client.post(`/captures/${id}/retract`)
}

export function restoreCapture(id) {
  return client.post(`/captures/${id}/restore`)
}

export function reocrCapture(id) {
  return client.post(`/captures/${id}/reocr`)
}

export function refineCapture(id) {
  return client.post(`/captures/${id}/refine`)
}

export function mergeCaptures(payload) {
  return client.post('/captures/merge', payload)
}

export function assignCapture(id, payload) {
  return client.post(`/captures/${id}/assign`, payload)
}
