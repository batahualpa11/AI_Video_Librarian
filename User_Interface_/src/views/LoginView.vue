<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { useAuthStore } from '../stores/auth'
import logo from '../assets/nyp_logo_2.png'

const auth = useAuthStore()
const router = useRouter()
const buttonEl = ref(null)
const error = ref(null)
const clientId = import.meta.env.VITE_GOOGLE_CLIENT_ID

let pollId = null

async function handleCredential(response) {
  error.value = null
  try {
    await auth.loginWithGoogle(response.credential)
    router.replace('/')
  } catch (e) {
    error.value = e.message
  }
}

function renderButton() {
  if (!window.google?.accounts?.id || !buttonEl.value) return false
  window.google.accounts.id.initialize({
    client_id: clientId,
    callback: handleCredential,
  })
  window.google.accounts.id.renderButton(buttonEl.value, {
    // The app's only theme (archiveDark, see plugins/vuetify.js) is dark, so
    // Google's default "outline" button (white background, dark text) reads
    // as low-contrast against the card. "filled_black" is Google's own
    // dark-mode-appropriate style. The button renders inside a cross-origin
    // Google iframe, so our CSS can't reach it -- this option is the actual
    // way to change its look.
    theme: 'filled_black',
    size: 'large',
  })
  return true
}

onMounted(() => {
  if (renderButton()) return
  // The Google Identity Services script (loaded async in index.html) may
  // not have finished loading yet -- poll briefly until it's ready.
  pollId = window.setInterval(() => {
    if (renderButton()) {
      window.clearInterval(pollId)
      pollId = null
    }
  }, 100)
})

onBeforeUnmount(() => {
  if (pollId) window.clearInterval(pollId)
})
</script>

<template>
  <v-container class="fill-height d-flex align-center justify-center">
    <v-card max-width="420" class="pa-8 text-center" elevation="4">
      <img :src="logo" alt="New York Post" class="mb-4" style="height: 48px; width: auto" />
      <div class="text-h5 mb-2">Video Librarian</div>
      <div class="text-body-2 text-medium-emphasis mb-6">
        Sign in with your work Google account to continue.
      </div>

      <v-alert v-if="error" type="error" variant="tonal" density="compact" class="mb-4" :text="error" />

      <div ref="buttonEl" class="d-flex justify-center" />
    </v-card>
  </v-container>
</template>
