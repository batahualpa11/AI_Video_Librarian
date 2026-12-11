import '@mdi/font/css/materialdesignicons.css'
import 'vuetify/styles'

import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'

export default createVuetify({
  components,
  directives,
  theme: {
    defaultTheme: 'archiveDark',
    themes: {
      archiveDark: {
        dark: true,
        colors: {
          background: '#121417',
          surface: '#1c2026',
          primary: '#4da3ff',
          secondary: '#8a94a6',
          error: '#ff5c5c',
          success: '#4caf7d',
          warning: '#ffb454',
        },
      },
    },
  },
})
