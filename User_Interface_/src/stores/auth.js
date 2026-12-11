import { defineStore } from 'pinia'

import { USE_MOCK } from '../api/client'

const TOKEN_KEY = 'nyp_video_librarian_token'
const USER_KEY = 'nyp_video_librarian_user'
const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000').replace(/\/$/, '')

const MOCK_USER = { email: 'demo@example.com', name: 'Demo User', picture: null }

function loadStoredUser() {
  const raw = localStorage.getItem(USER_KEY)
  if (!raw) return null
  try {
    return JSON.parse(raw)
  } catch {
    return null
  }
}

export const useAuthStore = defineStore('auth', {
  // In mock mode there's no real backend to authenticate against, so treat
  // the user as already signed in with a placeholder identity.
  state: () => ({
    token: USE_MOCK ? 'mock' : localStorage.getItem(TOKEN_KEY),
    user: USE_MOCK ? MOCK_USER : loadStoredUser(),
  }),

  getters: {
    isAuthenticated: (state) => Boolean(state.token),
  },

  actions: {
    async loginWithGoogle(credential) {
      const response = await fetch(`${API_BASE_URL}/auth/google`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ credential }),
      })
      const body = await response.json().catch(() => null)
      if (!response.ok) {
        throw new Error(body?.detail || `Sign-in failed with status ${response.status}`)
      }
      this.setSession(body.token, body.user)
    },

    setSession(token, user) {
      this.token = token
      this.user = user
      localStorage.setItem(TOKEN_KEY, token)
      localStorage.setItem(USER_KEY, JSON.stringify(user))
    },

    logout() {
      this.token = null
      this.user = null
      localStorage.removeItem(TOKEN_KEY)
      localStorage.removeItem(USER_KEY)
    },
  },
})
