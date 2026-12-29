import { defineConfigWithVueTs, vueTsConfigs } from '@vue/eslint-config-typescript'
import vue from 'eslint-plugin-vue'

export default defineConfigWithVueTs(
  { ignores: ['dist/', 'src/api-types.ts'] },
  vue.configs['flat/essential'],
  vueTsConfigs.recommended,
  {
    rules: {
      // Texts come from models and from GitHub, so they are always shown as text (ADR 0007).
      'vue/no-v-html': 'error',
      'vue/no-v-text-v-html-on-component': 'error',
      'no-restricted-properties': ['error', { property: 'innerHTML' }, { property: 'outerHTML' }],
    },
  },
)
