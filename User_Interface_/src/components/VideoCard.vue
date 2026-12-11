<script setup>
import { ref } from 'vue'

import { formatBytes } from '../utils/video'

defineProps({
  entry: { type: Object, required: true },
})

// Sits in front of the placeholder icon whenever there's no thumbnailUrl yet,
// or the image fails to load (thumbnail not generated yet, or ffmpeg
// couldn't read that file) -- never leaves a broken-image icon in its place.
const thumbnailFailed = ref(false)
</script>

<template>
  <v-card
    class="video-card h-100"
    hover
    :to="{ name: 'video-detail', params: { id: entry.id } }"
  >
    <div class="thumb d-flex align-center justify-center">
      <img
        v-if="entry.thumbnailUrl && !thumbnailFailed"
        :src="entry.thumbnailUrl"
        :alt="entry.name"
        loading="lazy"
        class="thumb-img"
        @error="thumbnailFailed = true"
      />
      <v-icon v-else icon="mdi-movie-open-outline" size="56" color="secondary" />
      <v-chip class="ext-chip" size="x-small" color="primary" variant="flat" label>
        {{ entry.extension.toUpperCase() }}
      </v-chip>
    </div>

    <v-card-item>
      <v-card-title class="text-body-1">{{ entry.name }}</v-card-title>
      <v-card-subtitle class="text-caption">{{ entry.directory }}</v-card-subtitle>
    </v-card-item>

    <v-card-text v-if="entry.size !== null" class="pt-0 text-caption text-secondary">
      {{ formatBytes(entry.size) }}
    </v-card-text>
  </v-card>
</template>

<style scoped>
.thumb {
  position: relative;
  height: 140px;
  overflow: hidden;
  background: linear-gradient(160deg, rgba(77, 163, 255, 0.12), rgba(0, 0, 0, 0.25));
}

.thumb-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.ext-chip {
  position: absolute;
  right: 8px;
  bottom: 8px;
}
</style>
