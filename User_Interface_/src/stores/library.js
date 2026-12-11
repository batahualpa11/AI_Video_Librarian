import { defineStore } from 'pinia'

import { api, ARCHIVE_ROOT, USE_MOCK } from '../api/client'
import { mockStreamFor } from '../api/mock'
import { pathsToEntries } from '../utils/video'

// Absolute archive path for a relative folder ('' is the root itself).
function folderAbsolutePath(folder) {
  return folder ? `${ARCHIVE_ROOT}/${folder}` : ARCHIVE_ROOT
}

// Videos are loaded one folder at a time (fs "ls_folder"), never as one
// recursive listing of the archive root -- a full listing's SQS reply
// exceeded the message size limit in production. The folder list itself
// (fs "folders") is small and fetched once up front.
export const useLibraryStore = defineStore('library', {
  state: () => ({
    folderPaths: [], // relative folder paths from the fs "folders" command
    foldersLoaded: false,
    entriesByFolder: {}, // relative folder path -> entries in its subtree
    loadingFolders: [], // relative folder paths with a listing in flight
    loading: false, // the folder list request itself
    error: null,
    query: '',
    extensionFilter: [],
    folderFilter: [], // selected relative folder paths
    sortBy: 'name',
  }),

  getters: {
    folders(state) {
      return state.folderPaths.map((dir) => ({
        title: dir === '' ? '/' : dir,
        value: dir,
      }))
    },

    // Every loaded entry, deduped: selected folders can nest (picking both
    // "2023" and "2023/Fowler" loads overlapping subtrees).
    entries(state) {
      const seen = new Set()
      const all = []
      for (const list of Object.values(state.entriesByFolder)) {
        for (const entry of list) {
          if (!seen.has(entry.id)) {
            seen.add(entry.id)
            all.push(entry)
          }
        }
      }
      return all
    },

    extensions() {
      return [...new Set(this.entries.map((e) => e.extension))].sort()
    },

    filteredEntries(state) {
      const seen = new Set()
      let result = []
      for (const folder of state.folderFilter) {
        for (const entry of state.entriesByFolder[folder] || []) {
          if (!seen.has(entry.id)) {
            seen.add(entry.id)
            result.push(entry)
          }
        }
      }
      const query = state.query.trim().toLowerCase()
      if (query) {
        result = result.filter(
          (e) => e.fileName.toLowerCase().includes(query) || e.directory.toLowerCase().includes(query),
        )
      }
      if (state.extensionFilter.length) {
        result = result.filter((e) => state.extensionFilter.includes(e.extension))
      }
      const sorted = [...result]
      if (state.sortBy === 'name') {
        sorted.sort((a, b) => a.fileName.localeCompare(b.fileName))
      } else if (state.sortBy === 'directory') {
        sorted.sort((a, b) => a.path.localeCompare(b.path))
      } else if (state.sortBy === 'newest') {
        // Real modified times come with ls_folder replies; reverse path
        // order (dates embedded in names) breaks ties and covers nulls.
        sorted.sort(
          (a, b) => (b.modified ?? 0) - (a.modified ?? 0) || b.path.localeCompare(a.path),
        )
      }
      return sorted
    },
  },

  actions: {
    async loadFolders(force = false) {
      if (this.foldersLoaded && !force) return
      this.loading = true
      this.error = null
      try {
        this.folderPaths = await api.listFolders(ARCHIVE_ROOT)
        this.foldersLoaded = true
      } catch (error) {
        this.error = error.message
      } finally {
        this.loading = false
      }
    },

    async loadFolder(folder, force = false) {
      if (!force && folder in this.entriesByFolder) return
      if (this.loadingFolders.includes(folder)) return
      this.loadingFolders.push(folder)
      try {
        const files = await api.listFolder(folderAbsolutePath(folder))
        const entries = pathsToEntries(files)
        if (USE_MOCK) {
          entries.forEach((entry) => {
            entry.mediaUrl = mockStreamFor(entry.path)
          })
        }
        this.entriesByFolder[folder] = entries
      } catch (error) {
        this.error = error.message
      } finally {
        this.loadingFolders = this.loadingFolders.filter((f) => f !== folder)
      }
    },

    // Called whenever the folder selection changes; each folder is fetched
    // once and then served from the cache.
    async loadSelectedFolders() {
      await Promise.all(this.folderFilter.map((folder) => this.loadFolder(folder)))
    },

    async refresh() {
      this.entriesByFolder = {}
      await this.loadFolders(true)
      await this.loadSelectedFolders()
    },

    findById(id) {
      return this.entries.find((e) => e.id === id) || null
    },

    async fetchSize(entry) {
      const size = await api.getFileSize(entry.path)
      if (size !== null) {
        const stored = this.findById(entry.id)
        if (stored) stored.size = size
      }
      return size
    },
  },
})
