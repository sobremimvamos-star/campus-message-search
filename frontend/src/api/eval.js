import client from './client'

export function getLabels() {
  return client.get('/eval/labels')
}

export function saveLabel(index, payload) {
  return client.put(`/eval/labels/${index}`, payload)
}
