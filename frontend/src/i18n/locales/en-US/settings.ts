import type { TranslationShape } from '../../resource-types'
import { settings as zhSettings } from '../zh-CN/settings'

export const settings = {
  account: {
    menuTitle: 'Account and settings',
    avatarAlt: 'Avatar',
    themeTitle: 'Theme',
    theme: {
      claude: 'Claude Warm Paper',
      crisp: 'GitHub Crisp Light',
      'solarized-light': 'Solarized Light',
      nord: 'Nord Soft Dark',
      'one-dark': 'VS Code One Dark',
      catppuccin: 'Catppuccin Mocha',
    },
    fontTitle: 'Font',
    font: {
      claude: 'Claude Editorial',
      sans: 'Modern Sans',
      mono: 'Coding Mono',
      fira: 'Fira / Cascadia',
      source: 'Source Han Sans',
      serif: 'Eye-care Serif',
    },
    fontSizeTitle: 'Font size',
    fontSize: {
      '12': '12px (Compact)',
      '13': '13px (Small)',
      '14': '14px (Standard)',
      '15': '15px (Comfortable)',
      '16': '16px (Large)',
      '18': '18px (4K XL)',
    },
    selfCheck: 'System check',
    signOut: 'Sign out',
  },
  language: {
    title: 'Interface language',
    menuLabel: 'Language',
    simplifiedChinese: '简体中文',
    english: 'English',
    switchAria: 'Switch interface language',
    quickSwitch: '简体中文',
  },
} as const satisfies TranslationShape<typeof zhSettings>
