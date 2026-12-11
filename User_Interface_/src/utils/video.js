export const VIDEO_EXTENSIONS = [
  'mp4', 'mov', 'mxf', 'avi', 'mkv', 'webm', 'm4v', 'mpg', 'mpeg', 'wmv', 'ts',
]

const MEDIA_BASE_URL = (import.meta.env.VITE_MEDIA_BASE_URL || '').replace(/\/$/, '')
const THUMBNAIL_BASE_URL = (import.meta.env.VITE_THUMBNAIL_BASE_URL || '').replace(/\/$/, '')

export function encodeVideoId(path) {
  return btoa(unescape(encodeURIComponent(path)))
    .replace(/\+/g, '-')
    .replace(/\//g, '_')
    .replace(/=+$/, '')
}

export function decodeVideoId(id) {
  const base64 = id.replace(/-/g, '+').replace(/_/g, '/')
  return decodeURIComponent(escape(atob(base64)))
}

export function extensionOf(path) {
  const dot = path.lastIndexOf('.')
  return dot === -1 ? '' : path.slice(dot + 1).toLowerCase()
}

export function isVideoPath(path) {
  return VIDEO_EXTENSIONS.includes(extensionOf(path))
}

/**
 * Turn a list of archive items into displayable video entries, dropping
 * directories and non-video files. Items are either plain path strings
 * (legacy fs/ls listings) or {path, size, modified} objects (fs ls_folder,
 * served from the backup service's SQLite index).
 */
export function pathsToEntries(items) {
  return items
    .map((item) => (typeof item === 'string' ? { path: item } : item))
    .filter((item) => item && typeof item.path === 'string' && isVideoPath(item.path))
    .map(({ path, size = null, modified = null }) => {
      const segments = path.split('/')
      const fileName = segments[segments.length - 1]
      const id = encodeVideoId(path)
      return {
        id,
        path,
        name: fileName.replace(/\.[^.]+$/, ''),
        fileName,
        directory: segments.slice(0, -1).join('/') || '/',
        extension: extensionOf(path),
        size,
        modified,
        mediaUrl: MEDIA_BASE_URL ? `${MEDIA_BASE_URL}${encodeURI(path)}` : null,
        // Thumbnails are generated server-side keyed by this same id (see
        // backup-service's src/fs.py: _thumbnail_id mirrors encodeVideoId
        // exactly), not requested from the API -- nginx serves the file
        // directly if it exists.
        thumbnailUrl: THUMBNAIL_BASE_URL ? `${THUMBNAIL_BASE_URL}/${id}.jpg` : null,
      }
    })
}

export function formatBytes(bytes) {
  if (bytes === null || bytes === undefined || Number.isNaN(Number(bytes))) return 'Unknown'
  let value = Number(bytes)
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${value.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`
}
