<script setup>
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api, USE_MOCK } from './api/client'
import { useAuthStore } from './stores/auth'
import logo from './assets/nyp_logo_2.png'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const health = ref('checking') // 'checking' | 'up' | 'down'
const backupDialog = ref(false)
const backupBusy = ref(false)
const snackbar = ref({ show: false, text: '', color: 'success' })

function logout() {
  auth.logout()
  router.push('/login')
}

async function checkHealth() {
  health.value = 'checking'
  try {
    await api.getHealthz()
    health.value = 'up'
  } catch {
    health.value = 'down'
  }
}

async function runBackup() {
  backupBusy.value = true
  try {
    const response = await api.postBackup()
    snackbar.value = {
      show: true,
      text: response?.message || 'Backup request sent to the archive service.',
      color: 'success',
    }
  } catch (error) {
    snackbar.value = { show: true, text: `Backup request failed: ${error.message}`, color: 'error' }
  } finally {
    backupBusy.value = false
    backupDialog.value = false
  }
}

onMounted(checkHealth)
</script>

<template>
  <v-app>
    <v-app-bar v-if="route.name !== 'login'" flat border>
      <v-app-bar-title>
        <router-link to="/" class="text-decoration-none text-high-emphasis d-flex align-center ga-2">
          <img :src="logo" alt="New York Post" style="height: 24px; width: auto" />
          Video Librarian
        </router-link>
      </v-app-bar-title>

      <v-chip
        v-if="USE_MOCK"
        class="mr-3"
        color="warning"
        size="small"
        variant="tonal"
        prepend-icon="mdi-flask-outline"
      >
        Sample data
      </v-chip>

      <v-chip
        class="mr-3"
        size="small"
        variant="tonal"
        :color="health === 'up' ? 'success' : health === 'down' ? 'error' : 'secondary'"
        :prepend-icon="health === 'up' ? 'mdi-check-circle' : health === 'down' ? 'mdi-alert-circle' : 'mdi-timer-sand'"
        @click="checkHealth"
      >
        API {{ health === 'up' ? 'online' : health === 'down' ? 'offline' : 'checking…' }}
      </v-chip>

      <v-btn
        class="mr-2"
        color="primary"
        variant="tonal"
        prepend-icon="mdi-cloud-upload-outline"
        @click="backupDialog = true"
      >
        Run backup
      </v-btn>

      <v-menu v-if="auth.user">
        <template #activator="{ props }">
          <v-btn variant="text" v-bind="props" class="text-none">
            <v-avatar size="28" class="mr-2">
              <v-img v-if="auth.user.picture" :src="auth.user.picture" :alt="auth.user.name" />
              <v-icon v-else icon="mdi-account-circle" />
            </v-avatar>
            {{ auth.user.name }}
          </v-btn>
        </template>
        <v-list>
          <v-list-item :subtitle="auth.user.email" />
          <v-divider />
          <v-list-item prepend-icon="mdi-logout" title="Sign out" @click="logout" />
        </v-list>
      </v-menu>
    </v-app-bar>

    <v-main>
      <router-view />
    </v-main>

    <v-dialog v-model="backupDialog" max-width="440">
      <v-card title="Run archive backup?">
        <v-card-text>
          This publishes a backup request to the archive service queue. The backup runs
          asynchronously on the archive host.
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="backupDialog = false">Cancel</v-btn>
          <v-btn color="primary" variant="flat" :loading="backupBusy" @click="runBackup">
            Run backup
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <v-snackbar v-model="snackbar.show" :color="snackbar.color" timeout="4000">
      {{ snackbar.text }}
    </v-snackbar>
  </v-app>
</template>
