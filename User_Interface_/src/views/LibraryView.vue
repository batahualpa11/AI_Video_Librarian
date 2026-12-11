<script setup>
import { onMounted, watch } from 'vue'
import { storeToRefs } from 'pinia'

import VideoCard from '../components/VideoCard.vue'
import { useLibraryStore } from '../stores/library'

const library = useLibraryStore()
const {
  entries,
  filteredEntries,
  loading,
  loadingFolders,
  error,
  query,
  extensionFilter,
  folderFilter,
  sortBy,
  extensions,
  folders,
} = storeToRefs(library)

const sortOptions = [
  { title: 'Name (A–Z)', value: 'name' },
  { title: 'Newest first', value: 'newest' },
  { title: 'Folder path', value: 'directory' },
]

onMounted(() => library.loadFolders())

// Selecting a folder is what loads its videos (each folder only fetches
// once; afterwards it's served from the store's cache).
watch(folderFilter, () => library.loadSelectedFolders(), { deep: true })
</script>

<template>
  <v-container fluid class="pa-6">
    <div class="d-flex flex-wrap align-center ga-4 mb-6">
      <v-text-field
        v-model="query"
        class="flex-grow-1"
        style="min-width: 260px"
        density="comfortable"
        variant="outlined"
        hide-details
        clearable
        prepend-inner-icon="mdi-magnify"
        label="Search the archive"
        placeholder="File name or folder…"
      />

      <v-select
        v-model="folderFilter"
        :items="folders"
        :loading="loading"
        style="max-width: 280px"
        density="comfortable"
        variant="outlined"
        hide-details
        multiple
        chips
        closable-chips
        clearable
        prepend-inner-icon="mdi-folder-outline"
        label="Folder"
      />

      <v-select
        v-model="extensionFilter"
        :items="extensions"
        style="max-width: 220px"
        density="comfortable"
        variant="outlined"
        hide-details
        multiple
        chips
        closable-chips
        clearable
        label="Format"
      />

      <v-select
        v-model="sortBy"
        :items="sortOptions"
        style="max-width: 200px"
        density="comfortable"
        variant="outlined"
        hide-details
        label="Sort by"
      />

      <v-btn
        icon="mdi-refresh"
        variant="tonal"
        :loading="loading || loadingFolders.length > 0"
        title="Reload from archive"
        @click="library.refresh()"
      />
    </div>

    <v-alert v-if="error" type="error" variant="tonal" class="mb-6" :text="error" />

    <v-progress-linear
      v-if="loadingFolders.length"
      indeterminate
      color="primary"
      class="mb-4"
    />

    <div v-if="loading" class="d-flex justify-center py-16">
      <v-progress-circular indeterminate color="primary" size="48" />
    </div>

    <v-empty-state
      v-else-if="!folderFilter.length"
      icon="mdi-folder-search-outline"
      title="Select a folder"
      text="Pick one or more folders from the Folder menu to load their videos."
    />

    <template v-else-if="filteredEntries.length">
      <div class="text-caption text-secondary mb-3">
        {{ filteredEntries.length }} of {{ entries.length }} loaded items
      </div>
      <v-row dense>
        <v-col
          v-for="entry in filteredEntries"
          :key="entry.id"
          cols="12"
          sm="6"
          md="4"
          lg="3"
          xl="2"
        >
          <VideoCard :entry="entry" />
        </v-col>
      </v-row>
    </template>

    <v-empty-state
      v-else-if="!error && !loadingFolders.length"
      icon="mdi-filmstrip-off"
      title="No videos found"
      :text="entries.length ? 'No items match the current search or filters.' : 'The selected folders contain no videos.'"
    />
  </v-container>
</template>
