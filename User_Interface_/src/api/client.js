// Client for nyp-video-librarian-api-service (FastAPI).
//
// Real endpoints:
//   GET  /healthz
//   POST /backup
//   POST /fs/ls      body: {"attributes": {"command": "ls", "path": "..."}}
//   POST /file_size  body: {"attributes": {"command": "file_size", "path": "..."}}
//
// /fs/ls forwards the command attributes verbatim to the backup service, so
// the folder-browsing commands ride the same endpoint:
//   {"command": "folders", "path": <root>}      -> ["2023/Fowler", ...] (relative)
//   {"command": "ls_folder", "path": <folder>}  -> [{path, size, modified}, ...]
//
// With VITE_USE_MOCK=true every call is served from src/api/mock.js instead.

import { mockApi } from './mock'

const BASE_URL = (import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000').replace(/\/$/, '')

export const USE_MOCK = import.meta.env.VITE_USE_MOCK === 'true'
export const ARCHIVE_ROOT = import.meta.env.VITE_ARCHIVE_ROOT || '/video_file_backup'

async function request(path, options = {}) {
  // Imported lazily (not at module top-level) to avoid a circular import:
  // the auth store doesn't depend on this module, but pulling it in at load
  // time would run before Pinia is guaranteed to be installed.
  const { useAuthStore } = await import('../stores/auth')
  const auth = useAuthStore()

  const headers = { 'Content-Type': 'application/json', ...options.headers }
  if (auth.token) {
    headers.Authorization = `Bearer ${auth.token}`
  }

  const response = await fetch(`${BASE_URL}${path}`, { ...options, headers })
  const body = await response.json().catch(() => null)

  if (response.status === 401) {
    auth.logout()
    throw new Error(body?.detail || 'Your session has expired. Please sign in again.')
  }
  if (!response.ok) {
    throw new Error(body?.error || body?.detail || `Request failed with status ${response.status}`)
  }
  // The FastAPI service reports SQS failures inside a 200 response.
  if (body && typeof body === 'object' && body.error) {
    throw new Error(body.error)
  }
  return body
}

/**
 * fs/ls replies travel back over SQS wrapped in an SQSMessage, and the raw
 * listing itself is a JSON-encoded string. Accept every shape along that
 * pipeline: a plain array, a JSON string of an array, or the wrapped
 * {command: {attributes: {message: ...}}} envelope.
 */
export function parseListing(body) {
  if (body == null) return null
  if (Array.isArray(body)) return body
  if (typeof body === 'string') {
    try {
      const parsed = JSON.parse(body)
      return Array.isArray(parsed) ? parsed : null
    } catch {
      return null
    }
  }
  if (typeof body === 'object') {
    const nested = body.command?.attributes?.message ?? body.attributes?.message ?? body.message
    if (nested !== undefined && nested !== body) return parseListing(nested)
  }
  return null
}

function parseSize(body) {
  if (body == null) return null
  if (typeof body === 'number') return body
  if (typeof body === 'string') {
    const value = Number(body)
    return Number.isNaN(value) ? null : value
  }
  if (typeof body === 'object') {
    const nested =
      body.size ??
      body.size_bytes ??
      body.command?.attributes?.message ??
      body.attributes?.message ??
      body.message
    if (nested !== undefined && nested !== body) return parseSize(nested)
  }
  return null
}

const realApi = {
  getHealthz: () => request('/healthz'),

  postBackup: () =>
    request('/backup', {
      method: 'POST',
      body: JSON.stringify({ attributes: { command: 'backup' } }),
    }),

  async listArchive(path) {
    const body = await request('/fs/ls', {
      method: 'POST',
      body: JSON.stringify({ attributes: { command: 'ls', path } }),
    })
    const listing = parseListing(body)
    if (listing === null) {
      throw new Error(
        'The archive service accepted the listing request but returned no data. ' +
          'Check that the backup service is running and consuming its queue.',
      )
    }
    return listing
  },

  async listFolders(root) {
    const body = await request('/fs/ls', {
      method: 'POST',
      body: JSON.stringify({ attributes: { command: 'folders', path: root } }),
    })
    const folders = parseListing(body)
    if (folders === null) {
      throw new Error(
        'The archive service returned no folder list. Check that the backup ' +
          'service is running and has finished indexing the archive.',
      )
    }
    return folders
  },

  async listFolder(path) {
    const body = await request('/fs/ls', {
      method: 'POST',
      body: JSON.stringify({ attributes: { command: 'ls_folder', path } }),
    })
    const files = parseListing(body)
    if (files === null) {
      throw new Error('The archive service returned no listing for this folder.')
    }
    return files
  },

  async getFileSize(path) {
    const body = await request('/file_size', {
      method: 'POST',
      body: JSON.stringify({ attributes: { command: 'file_size', path } }),
    })
    return parseSize(body)
  },
}

export const api = USE_MOCK ? mockApi : realApi
