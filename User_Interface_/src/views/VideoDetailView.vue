<script setup>
import { computed, onMounted, ref } from 'vue'

import { useLibraryStore } from '../stores/library'
import { decodeVideoId, formatBytes, pathsToEntries } from '../utils/video'

const props = defineProps({
  id: { type: String, required: true },
})

const library = useLibraryStore()
const sizeLoading = ref(false)
const sizeError = ref(null)
const playbackFailed = ref(false)

// With lazy folder loading the store may not contain this video (deep link,
// page reload), so the entry is reconstructed from the id itself -- the
// decoded path alone yields the media and thumbnail URLs.
const fallback = ref(null)
const entry = computed(() => library.findById(props.id) || fallback.value)
const path = computed(() => {
  try {
    return decodeVideoId(props.id)
  } catch {
    return null
  }
})

async function fetchSize() {
  if (!entry.value) return
  sizeLoading.value = true
  sizeError.value = null
  try {
    const size = await library.fetchSize(entry.value)
    if (size === null) {
      sizeError.value = 'The archive service did not return a size for this file.'
    } else if (fallback.value && entry.value === fallback.value) {
      fallback.value = { ...fallback.value, size }
    }
  } catch (error) {
    sizeError.value = error.message
  } finally {
    sizeLoading.value = false
  }
}

onMounted(async () => {
  // The folder list is only needed for navigating back to the library, but
  // kicking it off here keeps that navigation instant.
  await library.loadFolders()
  if (!library.findById(props.id) && path.value) {
    fallback.value = pathsToEntries([path.value])[0] || null
  }
  if (entry.value && entry.value.size === null) fetchSize()
})
</script>

<template>
  <v-container class="pa-6" max-width="1100">
    <v-btn variant="text" prepend-icon="mdi-arrow-left" :to="{ name: 'library' }" class="mb-4">
      Back to library
    </v-btn>

    <div v-if="library.loading" class="d-flex justify-center py-16">
      <v-progress-circular indeterminate color="primary" size="48" />
    </div>

    <v-empty-state
      v-else-if="!entry"
      icon="mdi-file-question-outline"
      title="Video not found"
      :text="path ? `No archive entry for ${path}` : 'This link does not point to a valid archive entry.'"
    />

    <template v-else>
      <h1 class="text-h5 mb-1">{{ entry.name }}</h1>
      <div class="text-body-2 text-secondary mb-6">{{ entry.path }}</div>

      <v-card class="mb-6" variant="flat" border>
        <video
          v-if="entry.mediaUrl && !playbackFailed"
          :src="entry.mediaUrl"
          class="player"
          controls
          preload="metadata"
          @error="playbackFailed = true"
        />
        <div v-else class="player d-flex flex-column align-center justify-center ga-3 text-secondary">
          <v-icon icon="mdi-video-off-outline" size="64" />
          <div class="text-body-2 px-6 text-center">
            {{ entry.mediaUrl
              ? 'This file could not be streamed from the media host.'
              : 'No media host is configured — set VITE_MEDIA_BASE_URL to enable playback.' }}
          </div>
        </div>
      </v-card>

      <v-card variant="flat" border title="Archive metadata">
        <v-table>
          <tbody>
            <tr>
              <td class="text-secondary" style="width: 180px">File name</td>
              <td>{{ entry.fileName }}</td>
            </tr>
            <tr>
              <td class="text-secondary">Folder</td>
              <td>{{ entry.directory }}</td>
            </tr>
            <tr>
              <td class="text-secondary">Format</td>
              <td class="text-uppercase">{{ entry.extension }}</td>
            </tr>
            <tr>
              <td class="text-secondary">Size</td>
              <td>
                <template v-if="sizeLoading">
                  <v-progress-circular indeterminate size="16" width="2" class="mr-2" />
                  Asking the archive…
                </template>
                <template v-else-if="entry.size !== null">{{ formatBytes(entry.size) }}</template>
                <template v-else>
                  <span class="text-secondary mr-3">Unknown</span>
                  <v-btn size="small" variant="tonal" @click="fetchSize">Fetch from archive</v-btn>
                </template>
              </td>
            </tr>
          </tbody>
        </v-table>
        <v-alert v-if="sizeError" type="warning" variant="tonal" class="ma-4 mt-0" :text="sizeError" />
      </v-card>
    </template>
  </v-container>
</template>

<style scoped>
.player {
  display: block;
  width: 100%;
  aspect-ratio: 16 / 9;
  background: #000;
}
</style>
