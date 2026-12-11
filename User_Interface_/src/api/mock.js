// Built-in sample data so the UI is fully usable before the backend's
// fs/ls endpoint returns listings. Enabled with VITE_USE_MOCK=true.

const ARCHIVE_ROOT = import.meta.env.VITE_ARCHIVE_ROOT || '/video_file_backup'

// Freely licensed sample videos so playback actually works in mock mode.
const SAMPLE_STREAMS = [
  'https://media.w3.org/2010/05/sintel/trailer.mp4',
  'https://media.w3.org/2010/05/bunny/movie.mp4',
  'https://test-videos.co.uk/vids/bigbuckbunny/mp4/h264/720/Big_Buck_Bunny_720_10s_1MB.mp4',
  'https://interactive-examples.mdn.mozilla.net/media/cc0-videos/flower.mp4',
]

const SAMPLE_FILES = [
  '2024/01/city-hall-presser-20240112.mp4',
  '2024/01/knicks-postgame-interview-20240118.mov',
  '2024/02/subway-flooding-broll-20240205.mp4',
  '2024/02/mayor-budget-address-20240214.mxf',
  '2024/03/st-patricks-parade-highlights-20240317.mp4',
  '2024/03/yankees-spring-training-20240322.mov',
  '2024/04/breaking-midtown-fire-raw-20240409.mp4',
  '2024/04/earth-day-union-square-20240422.webm',
  '2024/05/met-gala-arrivals-20240506.mp4',
  '2024/05/memorial-day-fleet-week-20240527.mov',
  '2024/06/pride-march-aerials-20240630.mp4',
  '2024/06/heatwave-coney-island-20240621.mp4',
  '2024/07/july-4-fireworks-east-river-20240704.mxf',
  '2024/08/us-open-qualifiers-20240820.mp4',
  '2024/09/un-general-assembly-arrivals-20240924.mov',
  '2024/10/village-halloween-parade-20241031.mp4',
  '2024/11/election-night-hq-20241105.mp4',
  '2024/11/macys-parade-balloon-inflation-20241127.mov',
  '2024/12/rockefeller-tree-lighting-20241204.mp4',
  '2025/01/new-years-times-square-confetti-20250101.mp4',
  '2025/02/lunar-new-year-chinatown-20250212.mov',
  '2025/03/madison-square-garden-broll-20250303.mp4',
  '2025/04/tribeca-festival-red-carpet-20250405.mp4',
  '2025/05/brooklyn-bridge-anniversary-20250524.mxf',
  '2025/06/governors-island-drone-20250614.mp4',
].map((rel) => `${ARCHIVE_ROOT}/${rel}`)

// Deterministic pseudo-random size per path so repeated lookups agree.
function sizeFor(path) {
  let hash = 0
  for (let i = 0; i < path.length; i += 1) {
    hash = (hash * 31 + path.charCodeAt(i)) >>> 0
  }
  return 50_000_000 + (hash % 3_950_000_000) // 50 MB – 4 GB
}

export function mockStreamFor(path) {
  let hash = 0
  for (let i = 0; i < path.length; i += 1) {
    hash = (hash * 31 + path.charCodeAt(i)) >>> 0
  }
  return SAMPLE_STREAMS[hash % SAMPLE_STREAMS.length]
}

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

export const mockApi = {
  async getHealthz() {
    await delay(150)
    return { message: 'healthz (mock)' }
  },

  async postBackup() {
    await delay(400)
    return { message: 'backup requested (mock)' }
  },

  async listArchive() {
    await delay(500)
    return SAMPLE_FILES
  },

  async listFolders(root) {
    await delay(300)
    const prefix = `${root.replace(/\/$/, '')}/`
    const folders = new Set()
    SAMPLE_FILES.forEach((path) => {
      if (!path.startsWith(prefix)) return
      // The folder and every ancestor, mirroring the real fs "folders" reply.
      let dir = path.slice(prefix.length).split('/').slice(0, -1).join('/')
      folders.add(dir)
      while (dir.includes('/')) {
        dir = dir.slice(0, dir.lastIndexOf('/'))
        folders.add(dir)
      }
    })
    return [...folders].sort()
  },

  async listFolder(path) {
    await delay(400)
    const prefix = `${path.replace(/\/$/, '')}/`
    return SAMPLE_FILES.filter((p) => p.startsWith(prefix)).map((p) => ({
      path: p,
      size: sizeFor(p),
      modified: null,
    }))
  },

  async getFileSize(path) {
    await delay(700)
    return sizeFor(path)
  },
}
